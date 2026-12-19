package spool

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestRetireSeveralAndReopen(t *testing.T) {
	dir := t.TempDir()
	q := mustOpen(t, dir, 1<<20)
	if err := q.Append(fixture()); err != nil {
		t.Fatal(err)
	}
	size := q.Stats().Bytes
	if err := q.Close(); err != nil {
		t.Fatal(err)
	}
	q = mustOpen(t, dir, size*5)
	for i := 0; i < 4; i++ {
		if err := q.Append(fixture()); err != nil {
			t.Fatal(err)
		}
	}
	old := append([]entry(nil), q.state.Entries...)
	_, _, stale, err := q.Next()
	if err != nil {
		t.Fatal(err)
	}
	rs := fixture()
	rs[0].Err = strings.Repeat("z", int(2*size+size/2))
	if err := q.Append(rs); err != nil {
		t.Fatal(err)
	}
	if q.Stats().Dropped != 4 || q.Stats().Batches != 2 {
		t.Fatal(q.Stats())
	}
	if err := stale(); err != nil {
		t.Fatal(err)
	}
	for _, e := range old[:4] {
		if _, err := os.Stat(filepath.Join(dir, e.ID+".batch")); !os.IsNotExist(err) {
			t.Fatal("orphan remained", err)
		}
	}
	if err := q.Close(); err != nil {
		t.Fatal(err)
	}
	q = mustOpen(t, dir, size*5)
	defer q.Close()
	id, _, _, err := q.Next()
	if err != nil || id != old[4].ID {
		t.Fatal("surviving head lost", id, err)
	}
}

func TestRetirementFailurePoisonsWriter(t *testing.T) {
	dir := t.TempDir()
	q := mustOpen(t, dir, 1<<20)
	if err := q.Append(fixture()); err != nil {
		t.Fatal(err)
	}
	id, _, ack, err := q.Next()
	if err != nil {
		t.Fatal(err)
	}
	name := filepath.Join(dir, id+".batch")
	if err = os.Remove(name); err != nil {
		t.Fatal(err)
	}
	if err = os.Mkdir(name, 0700); err != nil {
		t.Fatal(err)
	}
	block := filepath.Join(name, "nested")
	if err = os.WriteFile(block, []byte("block removal"), 0600); err != nil {
		t.Fatal(err)
	}
	if err = ack(); err == nil || q.Append(fixture()) == nil {
		t.Fatal("cleanup failure failed open")
	}
	if err = q.Close(); err != nil {
		t.Fatal(err)
	}
	if err = os.Remove(block); err != nil {
		t.Fatal(err)
	}
	q = mustOpen(t, dir, 1<<20)
	defer q.Close()
	if q.Stats() != (Stats{}) {
		t.Fatal("committed ACK lost")
	}
}
func TestFailedWriteForcesRecoverySweep(t *testing.T) {
	dir := t.TempDir()
	q := mustOpen(t, dir, 1<<20)
	defer q.Close()
	manifestPath := filepath.Join(dir, "manifest.json")
	if err := os.Rename(manifestPath, manifestPath+".saved"); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(manifestPath, 0700); err != nil {
		t.Fatal(err)
	}
	if err := q.Append(fixture()); err == nil || !q.sweep {
		t.Fatal("missing recovery after failed manifest")
	}
	if err := os.Remove(manifestPath); err != nil {
		t.Fatal(err)
	}
	if err := os.Rename(manifestPath+".saved", manifestPath); err != nil {
		t.Fatal(err)
	}
	leftover := filepath.Join(dir, ".pw-tmp-remaining")
	if err := os.WriteFile(leftover, nil, 0600); err != nil {
		t.Fatal(err)
	}
	if err := q.Append(fixture()); err != nil || q.sweep {
		t.Fatal("unexpected sweep state", err)
	}
	if _, err := os.Stat(leftover); !os.IsNotExist(err) {
		t.Fatal("did not clean residue")
	}
}
