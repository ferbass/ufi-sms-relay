package main

import (
	"fmt"
	"os"
	"strconv"
	"strings"
	"sync"
	"time"
)

const railFile = "/sys/class/power_supply/battery/voltage_now"

// The stick has no battery: the "battery" reading is its internal supply rail,
// fed from USB. The lowest value seen shows how far the rail sags under load.
var rail struct {
	sync.Mutex
	now, min, max int
	samples       int
}

func readMicrovolts(path string) (int, bool) {
	b, err := os.ReadFile(path)
	if err != nil {
		return 0, false
	}
	v, err := strconv.Atoi(strings.TrimSpace(string(b)))
	return v, err == nil && v > 0
}

func recordRail(uv int) {
	rail.Lock()
	defer rail.Unlock()
	rail.now = uv
	if rail.samples == 0 || uv < rail.min {
		rail.min = uv
	}
	if uv > rail.max {
		rail.max = uv
	}
	rail.samples++
}

func watchRail() {
	for {
		if uv, ok := readMicrovolts(railFile); ok {
			recordRail(uv)
		}
		time.Sleep(2 * time.Second)
	}
}

func volts(uv int) string { return fmt.Sprintf("%.2f V", float64(uv)/1e6) }

func powerRows() [][2]any {
	rail.Lock()
	defer rail.Unlock()
	if rail.samples == 0 {
		return [][2]any{{"Supply rail", "unknown"}}
	}
	return [][2]any{
		{"Supply rail", volts(rail.now)},
		{"Rail since start", fmt.Sprintf("lowest %s, highest %s (%d readings)", volts(rail.min), volts(rail.max), rail.samples)},
	}
}
