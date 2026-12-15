package main

import (
	"strings"
	"testing"
	"time"
)

func TestObserveCountsDisconnections(t *testing.T) {
	drops.Lock()
	drops.dropLog = dropLog{Boot: "a"}
	drops.known, drops.registered, drops.everRegistered = false, false, false
	drops.Unlock()
	at := time.Unix(1_800_000_000, 0)
	step := func(reg bool) bool { at = at.Add(15 * time.Second); return observe(reg, at) }

	// Searching after a start is neither a disconnection nor time without network
	if step(false) || step(false) {
		t.Fatal("the search after a start was recorded")
	}
	step(true)
	step(true)
	if !step(false) || drops.Count != 1 {
		t.Fatalf("first drop: count %d", drops.Count)
	}
	step(false)
	step(false)
	step(true)
	if drops.Count != 1 || drops.OffSeconds != 45 {
		t.Fatalf("after recovery: count %d, off %d s", drops.Count, drops.OffSeconds)
	}
	step(false)
	// A long pause between readings (the program was stopped) is not counted as time off
	at = at.Add(10 * time.Minute)
	observe(false, at)
	if drops.Count != 2 || drops.OffSeconds != 45 {
		t.Fatalf("second drop: count %d, off %d s", drops.Count, drops.OffSeconds)
	}

	row := dropRows(func(time.Time) string { return "WHEN" })[0][1].(string)
	for _, want := range []string{"2 since the stick started", "last WHEN", "45s without network", "disconnected now"} {
		if !strings.Contains(row, want) {
			t.Errorf("row %q lacks %q", row, want)
		}
	}
}

func TestDropRowsNone(t *testing.T) {
	drops.Lock()
	drops.dropLog = dropLog{}
	drops.Unlock()
	if got := dropRows(nil)[0][1]; got != "none since the stick started" {
		t.Errorf("got %q", got)
	}
}

func TestSimReadIsRare(t *testing.T) {
	simReadAt = time.Time{}
	at := time.Unix(1_800_000_000, 0)
	if !simDue(at) {
		t.Fatal("the first poll must read the SIM")
	}
	if simDue(at.Add(10*time.Second)) || simDue(at.Add(59*time.Minute)) {
		t.Fatal("the SIM was read again within the hour")
	}
	if !simDue(at.Add(61 * time.Minute)) {
		t.Fatal("the SIM was not read after an hour")
	}
}
