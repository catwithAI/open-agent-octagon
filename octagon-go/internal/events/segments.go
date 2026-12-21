package events

import (
	"bufio"
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"hash"
	"io"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
)

type Limits struct{ MaxBytes, MaxRecords int64 }
type SegmentMeta struct {
	Name    string `json:"name"`
	Bytes   int64  `json:"bytes"`
	Records int64  `json:"records"`
	SHA256  string `json:"sha256"`
}
type Manifest struct {
	Version  int           `json:"version"`
	Segments []SegmentMeta `json:"segments"`
}

type Writer struct {
	dir      string
	limits   Limits
	file     *os.File
	buf      *bufio.Writer
	hash     hashWriter
	meta     SegmentMeta
	manifest Manifest
}
type hashWriter struct{ h hash.Hash }

// NewWriter appends to a segment directory. Existing sealed segments are left
// untouched; a crash can only affect the active tail segment.
func NewWriter(dir string, limits Limits) (*Writer, error) {
	if limits.MaxBytes < 1 || limits.MaxRecords < 1 {
		return nil, errors.New("invalid segment limits")
	}
	if err := os.MkdirAll(dir, 0o750); err != nil {
		return nil, err
	}
	w := &Writer{dir: dir, limits: limits, manifest: Manifest{Version: 1}}
	return w, nil
}

func (w *Writer) Append(raw []byte) error {
	raw = bytesTrimSpace(raw)
	if len(raw) == 0 {
		return nil
	}
	if !json.Valid(raw) {
		return errors.New("event is not valid JSON")
	}
	line := append(append([]byte(nil), raw...), '\n')
	if w.file == nil {
		if err := w.open(); err != nil {
			return err
		}
	}
	if w.meta.Records > 0 && (w.meta.Bytes+int64(len(line)) > w.limits.MaxBytes || w.meta.Records >= w.limits.MaxRecords) {
		if err := w.Seal(); err != nil {
			return err
		}
		if err := w.open(); err != nil {
			return err
		}
	}
	if _, err := w.buf.Write(line); err != nil {
		return err
	}
	if _, err := w.hash.Write(line); err != nil {
		return err
	}
	w.meta.Bytes += int64(len(line))
	w.meta.Records++
	return nil
}

func (w *Writer) open() error {
	name := fmt.Sprintf("%06d.jsonl", len(w.manifest.Segments)+1)
	path := filepath.Join(w.dir, name)
	f, err := os.OpenFile(path, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o640)
	if err != nil {
		return err
	}
	w.file = f
	w.buf = bufio.NewWriterSize(f, 64<<10)
	w.hash = hashWriter{h: sha256.New()}
	w.meta = SegmentMeta{Name: name}
	return nil
}

func (w *Writer) Seal() error {
	if w.file == nil {
		return nil
	}
	if err := w.buf.Flush(); err != nil {
		return err
	}
	if err := w.file.Sync(); err != nil {
		return err
	}
	w.meta.SHA256 = hex.EncodeToString(w.hash.h.Sum(nil))
	w.manifest.Segments = append(w.manifest.Segments, w.meta)
	if err := writeManifest(w.dir, w.manifest); err != nil {
		return err
	}
	if err := w.file.Close(); err != nil {
		return err
	}
	w.file = nil
	w.buf = nil
	return nil
}

func (w *Writer) Close() error { return w.Seal() }

func writeManifest(dir string, m Manifest) error {
	data, err := json.MarshalIndent(m, "", "  ")
	if err != nil {
		return err
	}
	tmp := filepath.Join(dir, "manifest.json.tmp")
	final := filepath.Join(dir, "manifest.json")
	if err = os.WriteFile(tmp, append(data, '\n'), 0o640); err != nil {
		return err
	}
	return os.Rename(tmp, final)
}

func Iterate(dir string, fn func(record []byte) error) error {
	entries, err := os.ReadDir(dir)
	if err != nil {
		return err
	}
	var names []string
	for _, e := range entries {
		if !e.IsDir() && strings.HasSuffix(e.Name(), ".jsonl") {
			names = append(names, e.Name())
		}
	}
	sort.Strings(names)
	for _, name := range names {
		f, err := os.Open(filepath.Join(dir, name))
		if err != nil {
			return err
		}
		s := bufio.NewScanner(f)
		s.Buffer(make([]byte, 64<<10), 16<<20)
		for s.Scan() {
			if err := fn(append([]byte(nil), s.Bytes()...)); err != nil {
				f.Close()
				return err
			}
		}
		errScan := s.Err()
		errClose := f.Close()
		if errScan != nil {
			return errScan
		}
		if errClose != nil {
			return errClose
		}
	}
	return nil
}

func bytesTrimSpace(b []byte) []byte { return bytes.TrimSpace(b) }
func (w *Writer) String() string     { return strconv.FormatInt(w.meta.Records, 10) }

var _ io.Writer = (*hashWriter)(nil)

func (h *hashWriter) Write(p []byte) (int, error) { return h.h.Write(p) }

// Page contains bounded event records. Cursor is an opaque decimal record offset
// for now; the API can later replace it with a segment/line token.
type Page struct {
	Items      [][]byte
	NextCursor string
}

func ReadPage(dir string, cursor int, limit int) (Page, error) {
	if cursor < 0 {
		cursor = 0
	}
	if limit < 1 {
		limit = 50
	}
	if limit > 500 {
		limit = 500
	}
	page := Page{Items: make([][]byte, 0, limit)}
	index := 0
	err := Iterate(dir, func(record []byte) error {
		if index < cursor {
			index++
			return nil
		}
		if len(page.Items) < limit {
			page.Items = append(page.Items, record)
			index++
			return nil
		}
		return errPageFull{}
	})
	if err != nil {
		if _, ok := err.(errPageFull); !ok {
			return Page{}, err
		}
	}
	if _, full := err.(errPageFull); full {
		page.NextCursor = strconv.Itoa(cursor + limit)
	}
	return page, nil
}

type errPageFull struct{}

func (errPageFull) Error() string { return "page full" }

func ReadFilePage(path string, cursor, limit int) (Page, error) {
	if cursor < 0 {
		cursor = 0
	}
	if limit < 1 {
		limit = 50
	}
	if limit > 500 {
		limit = 500
	}
	f, err := os.Open(path)
	if err != nil {
		return Page{}, err
	}
	defer f.Close()
	page := Page{Items: make([][]byte, 0, limit)}
	index := 0
	s := bufio.NewScanner(f)
	s.Buffer(make([]byte, 64<<10), 16<<20)
	for s.Scan() {
		if index < cursor {
			index++
			continue
		}
		if len(page.Items) >= limit {
			page.NextCursor = strconv.Itoa(cursor + limit)
			break
		}
		page.Items = append(page.Items, append([]byte(nil), s.Bytes()...))
		index++
	}
	if err := s.Err(); err != nil {
		return Page{}, err
	}
	return page, nil
}
