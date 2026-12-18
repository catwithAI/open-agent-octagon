package events

import (
	"os"
	"path/filepath"
	"testing"
)

func TestSegmentsStreamAndRotate(t *testing.T) {
	dir := t.TempDir()
	w, err := NewWriter(filepath.Join(dir, "events"), Limits{MaxBytes: 20, MaxRecords: 2})
	if err != nil {
		t.Fatal(err)
	}
	for _, v := range []string{`{"n":1}`, `{"n":2}`, `{"n":3}`} {
		if err := w.Append([]byte(v)); err != nil {
			t.Fatal(err)
		}
	}
	if err := w.Close(); err != nil {
		t.Fatal(err)
	}
	count := 0
	if err := Iterate(filepath.Join(dir, "events"), func([]byte) error { count++; return nil }); err != nil {
		t.Fatal(err)
	}
	if count != 3 {
		t.Fatalf("count=%d", count)
	}
	if _, err := os.Stat(filepath.Join(dir, "events", "manifest.json")); err != nil {
		t.Fatal(err)
	}
}

func TestReadPageAndLegacyFile(t *testing.T) {
	dir := filepath.Join(t.TempDir(), "events")
	w, err := NewWriter(dir, Limits{MaxBytes: 1000, MaxRecords: 100})
	if err != nil {
		t.Fatal(err)
	}
	for _, v := range []string{`{"n":1}`, `{"n":2}`, `{"n":3}`} {
		if err := w.Append([]byte(v)); err != nil {
			t.Fatal(err)
		}
	}
	if err := w.Close(); err != nil {
		t.Fatal(err)
	}
	page, err := ReadPage(dir, 1, 1)
	if err != nil || len(page.Items) != 1 || page.NextCursor != "2" {
		t.Fatalf("page=%+v err=%v", page, err)
	}
	legacy := filepath.Join(t.TempDir(), "events.jsonl")
	if err := os.WriteFile(legacy, []byte(`{"n":1}
{"n":2}
`), 0o640); err != nil {
		t.Fatal(err)
	}
	page, err = ReadFilePage(legacy, 1, 1)
	if err != nil || len(page.Items) != 1 || page.NextCursor != "" {
		t.Fatalf("legacy page=%+v err=%v", page, err)
	}
}
