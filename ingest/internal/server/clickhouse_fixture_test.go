package server_test

import (
	"encoding/xml"
	"os"
	"testing"
)

// The pinned ClickHouse build can consume almost the old 128-worker ceiling
// in background tasks. Keep integration tests on the deployed limits, even
// when running the fixture-only suite without Docker.
func TestClickHouseFixturePoolParity(t *testing.T) {
	type limits struct {
		Threads int   `xml:"max_thread_pool_size"`
		Queue   int   `xml:"thread_pool_queue_size"`
		Idle    int   `xml:"max_thread_pool_free_size"`
		Memory  int64 `xml:"max_server_memory_usage"`
	}
	read := func(path string) limits {
		t.Helper()
		raw, err := os.ReadFile(path)
		if err != nil {
			t.Fatal(err)
		}
		var l limits
		if err := xml.Unmarshal(raw, &l); err != nil {
			t.Fatal(err)
		}
		return l
	}
	deployment := read("../../../infra/modules/clickhouse/clickhouse.xml")
	fixture := read("testdata/clickhouse.xml")
	if fixture != deployment {
		t.Fatalf("ClickHouse fixture %+v differs from module %+v", fixture, deployment)
	}
}
