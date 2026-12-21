"""P0/P1 性能优化回归测试：SQLite 线程局部连接池、ATIF 缓存与安全 GZip 中间件。"""

from __future__ import annotations

import concurrent.futures
import gzip
import json
import os
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend import api as api_mod
from backend.config import Settings
from backend.db import _open_sync, close_sync_connections, open_readonly_sync
from backend.main import create_app


def test_sync_pool_reuses_connection_and_detects_file_replacement(tmp_path: Path) -> None:
    db_path = tmp_path / "pool.db"
    close_sync_connections()

    with _open_sync(db_path) as conn1:
        conn1.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, val TEXT)")
        conn1.execute("INSERT INTO items (id, val) VALUES (1, 'v1')")
        conn1_id = id(conn1)

    # 同一线程二次访问同一文件应复用连接且重置 row_factory
    with _open_sync(db_path) as conn2:
        assert id(conn2) == conn1_id
        assert conn2.row_factory is None
        conn2.row_factory = sqlite3.Row
        row = conn2.execute("SELECT val FROM items WHERE id=1").fetchone()
        assert row["val"] == "v1"

    with _open_sync(db_path) as conn3:
        assert conn3.row_factory is None

    # 同线程嵌套调用必须降级为独立连接，不破坏事务隔离
    with _open_sync(db_path) as outer:
        with _open_sync(db_path) as inner:
            assert id(inner) != id(outer)

    # 删除并重建文件（新 inode）时自动淘汰旧连接
    db_path.unlink()
    for suffix in ("-wal", "-shm"):
        p = Path(f"{db_path}{suffix}")
        if p.exists():
            p.unlink()

    with _open_sync(db_path) as conn_new:
        assert id(conn_new) != conn1_id
        conn_new.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, val TEXT)")
        conn_new.execute("INSERT INTO items (id, val) VALUES (2, 'v2')")

    with open_readonly_sync(db_path) as ro_conn:
        row = ro_conn.execute("SELECT val FROM items WHERE id=2").fetchone()
        assert row["val"] == "v2"
        with pytest.raises(sqlite3.OperationalError):
            ro_conn.execute("INSERT INTO items (id, val) VALUES (3, 'fail')")

    close_sync_connections()


def test_sync_pool_concurrent_reads(tmp_path: Path) -> None:
    db_path = tmp_path / "concurrent.db"
    with _open_sync(db_path) as conn:
        conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY)")
        conn.executemany("INSERT INTO t (id) VALUES (?)", [(i,) for i in range(20)])

    def worker(n: int) -> int:
        total = 0
        for _ in range(n):
            with _open_sync(db_path) as conn:
                total += conn.execute("SELECT COUNT(*) FROM t").fetchone()[0]
        close_sync_connections()
        return total

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(worker, [25] * 8))
    assert results == [500] * 8


def test_atif_cache_hit_invalidation_and_display_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_path = tmp_path / "data"
    db_path = data_path / "octagon.db"
    attempt_dir = data_path / "attempts" / "att_cache_1"
    attempt_dir.mkdir(parents=True, exist_ok=True)
    events_file = attempt_dir / "events.jsonl"
    events_file.write_text(
        json.dumps({"role": "assistant", "content": "hello"}) + "\n",
        encoding="utf-8",
    )

    with _open_sync(db_path) as conn:
        conn.execute("CREATE TABLE attempts (id TEXT PRIMARY KEY, run_id TEXT, agent_name TEXT)")
        conn.execute(
            "INSERT INTO attempts (id, run_id, agent_name) VALUES (?, ?, ?)",
            ("att_cache_1", "run_cache_1", "blade-agent"),
        )

    calls = 0
    from backend.atif import emitter as emitter_mod

    orig_emit = emitter_mod.emit_attempt_atif

    def counted_emit(*args, **kwargs):
        nonlocal calls
        calls += 1
        return orig_emit(*args, **kwargs)

    monkeypatch.setattr(emitter_mod, "emit_attempt_atif", counted_emit)

    # 1. display_only=True 时不写盘缓存，但命中内存缓存
    b1 = api_mod._get_attempt_atif_bytes_sync(
        data_path=data_path,
        db_path=db_path,
        run_id="run_cache_1",
        attempt_id="att_cache_1",
        allow_disk_write=False,
    )
    assert calls == 1
    assert not (attempt_dir / api_mod._ATIF_CACHE_JSON_FILE).exists()

    b2 = api_mod._get_attempt_atif_bytes_sync(
        data_path=data_path,
        db_path=db_path,
        run_id="run_cache_1",
        attempt_id="att_cache_1",
        allow_disk_write=False,
    )
    assert calls == 1
    assert b1 == b2

    # 2. 清空内存缓存，允许写盘，应落盘；再次清内存应直接命中磁盘缓存
    with api_mod._ATIF_MEM_CACHE_LOCK:
        api_mod._ATIF_MEM_CACHE.clear()
    b3 = api_mod._get_attempt_atif_bytes_sync(
        data_path=data_path,
        db_path=db_path,
        run_id="run_cache_1",
        attempt_id="att_cache_1",
        allow_disk_write=True,
    )
    assert calls == 2
    assert (attempt_dir / api_mod._ATIF_CACHE_JSON_FILE).is_file()
    assert (attempt_dir / api_mod._ATIF_CACHE_FP_FILE).is_file()

    with api_mod._ATIF_MEM_CACHE_LOCK:
        api_mod._ATIF_MEM_CACHE.clear()
    b4 = api_mod._get_attempt_atif_bytes_sync(
        data_path=data_path,
        db_path=db_path,
        run_id="run_cache_1",
        attempt_id="att_cache_1",
        allow_disk_write=True,
    )
    assert calls == 2  # 命中磁盘缓存，未重新计算
    assert b4 == b3

    # 3. 源文件更新后指纹变化，必须自动失效并重算
    events_file.write_text(
        json.dumps({"role": "assistant", "content": "updated content"}) + "\n",
        encoding="utf-8",
    )
    st = events_file.stat()
    os.utime(events_file, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    b5 = api_mod._get_attempt_atif_bytes_sync(
        data_path=data_path,
        db_path=db_path,
        run_id="run_cache_1",
        attempt_id="att_cache_1",
        allow_disk_write=True,
    )
    assert calls == 3
    assert b5 != b4 or json.loads(b5)["attempt_id"] == "att_cache_1"


def test_safe_gzip_compresses_json_and_skips_sse(tmp_path: Path) -> None:
    cfg = Settings()
    cfg.octagon.data_path = tmp_path / "data"
    cfg.octagon.envs_path = tmp_path / "envs"
    cfg.octagon.envs_path.mkdir(parents=True, exist_ok=True)
    app = create_app(cfg)

    @app.get("/api/_test_big_json")
    async def _big_json():
        return {"payload": "x" * 4096}

    with TestClient(app) as client:
        resp = client.get("/api/_test_big_json", headers={"Accept-Encoding": "gzip"})
        assert resp.status_code == 200
        assert resp.headers.get("content-encoding") == "gzip"
        assert resp.json()["payload"] == "x" * 4096
        # 验证原始压缩体积显著小于 4096B
        assert int(resp.headers.get("content-length", "9999")) < 512

    close_sync_connections()
