package main

import "testing"

func TestPowerRows(t *testing.T) {
	if got := powerRows(); got[0][1] != "unknown" {
		t.Errorf("no readings: %v", got)
	}
	for _, uv := range []int{3480000, 3310000, 3520000} {
		recordRail(uv)
	}
	got := powerRows()
	if got[0][1] != "3.52 V" || got[1][1] != "lowest 3.31 V, highest 3.52 V (3 readings)" {
		t.Errorf("rows: %v", got)
	}
}
