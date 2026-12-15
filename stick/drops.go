package main

import (
	"encoding/json"
	"fmt"
	"os"
	"strings"
	"sync"
	"time"
)

const (
	dropsFile  = "/data/smsstick/drops.json"
	bootIDFile = "/proc/sys/kernel/random/boot_id"
	dropsEvery = 15 * time.Second
)

// dropLog counts how often the stick lost the mobile network since it last
// started. It is kept in a file so that a program update does not reset it;
// a new boot id (the stick restarted) does.
type dropLog struct {
	Boot       string `json:"boot"`
	Count      int    `json:"count"`
	Last       int64  `json:"last"`
	OffSeconds int64  `json:"off_seconds"`
}

var drops struct {
	sync.Mutex
	dropLog
	known, registered, everRegistered bool
	seen                              time.Time
}

// observe records one reading of the registration state and reports whether
// the log changed. The first reading only sets the starting point, and time
// without network counts only after the stick has been registered once, so
// the search right after a start is not a disconnection.
func observe(registered bool, now time.Time) bool {
	drops.Lock()
	defer drops.Unlock()
	changed := false
	if drops.known {
		if drops.registered && !registered {
			drops.Count++
			drops.Last = now.Unix()
			changed = true
		}
		if !drops.registered && drops.everRegistered {
			if gap := now.Sub(drops.seen); gap > 0 && gap < 4*dropsEvery {
				drops.OffSeconds += int64(gap / time.Second)
				changed = true
			}
		}
	}
	drops.known, drops.registered, drops.seen = true, registered, now
	if registered {
		drops.everRegistered = true
	}
	return changed
}

func loadDrops(boot string) {
	drops.Lock()
	defer drops.Unlock()
	var saved dropLog
	if b, err := os.ReadFile(dropsFile); err == nil && json.Unmarshal(b, &saved) == nil && saved.Boot == boot {
		drops.dropLog = saved
		drops.everRegistered = saved.Count > 0
		return
	}
	drops.dropLog = dropLog{Boot: boot}
}

func saveDrops() {
	drops.Lock()
	b, _ := json.Marshal(drops.dropLog)
	drops.Unlock()
	if err := os.WriteFile(dropsFile+".tmp", b, 0o600); err == nil {
		os.Rename(dropsFile+".tmp", dropsFile)
	}
}

func watchDrops() {
	boot, _ := os.ReadFile(bootIDFile)
	loadDrops(strings.TrimSpace(string(boot)))
	for {
		if dump, _ := radioState(); strings.Contains(dump, "mServiceState") {
			f := strings.Fields(dumpValue(dump, "mServiceState"))
			if observe(len(f) > 0 && f[0] == "0", time.Now()) {
				saveDrops()
			}
		}
		time.Sleep(dropsEvery)
	}
}

func dropRows(format func(time.Time) string) [][2]any {
	drops.Lock()
	defer drops.Unlock()
	if drops.Count == 0 {
		return [][2]any{{"Disconnections", "none since the stick started"}}
	}
	text := fmt.Sprintf("%d since the stick started · last %s · %s without network",
		drops.Count, format(time.Unix(drops.Last, 0)), (time.Duration(drops.OffSeconds) * time.Second).String())
	if !drops.registered {
		text += " · disconnected now"
	}
	return [][2]any{{"Disconnections", text}}
}
