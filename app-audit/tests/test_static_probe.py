"""Tests for Layer 1c static source smell probe."""

from pathlib import Path

from app_audit.models import AuditTarget
from app_audit.probes.static_source import run_static_probe


def test_static_probe_detects_real_factory_smells(tmp_path: Path) -> None:
    (tmp_path / "generated").mkdir()
    (tmp_path / "generated" / "client.ts").write_text("export function createBlueprintClient() {}", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "api.ts").write_text(
        "import PocketBase from 'pocketbase'\nexport const pb = new PocketBase('/')\n",
        encoding="utf-8",
    )
    (tmp_path / "src" / "Issue.tsx").write_text(
        """
        export function Issue({ card, users }) {
          const staff = users.filter(u => ['罗安', '周宁'].includes(u.name))
          const fn = () => pb.send('/api/actions/freezeCard', { method: 'POST', body: { id: card.id } })
          return <div>{card.expand?.cardType?.[0]?.name}</div>
        }
        """,
        encoding="utf-8",
    )
    (tmp_path / "src" / "Login.tsx").write_text(
        "export function Login() { return <div>测试账号（统一密码 Crm@2026test）</div> }",
        encoding="utf-8",
    )

    target = AuditTarget(
        name="样本应用",
        base_url="http://127.0.0.1:21000",
        source_dir=str(tmp_path),
        known_person_names=["罗安", "周宁", "何川"],
    )
    findings, summary = run_static_probe(target)
    assert summary.status == "ok"
    titles = [f.title for f in findings]
    assert any("绕过蓝图强类型客户端" in t for t in titles)
    assert any("expand 错当数组" in t for t in titles)
    assert any("autoCancellation(false)" in t for t in titles)
    assert any("硬编码具体员工姓名" in t for t in titles)
    assert any("明文展示测试密码" in t for t in titles)
