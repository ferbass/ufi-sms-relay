package main

import (
	"fmt"
	"html/template"
	"os"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"time"
)

var serviceStates = map[string]string{"0": "registered", "1": "not registered", "2": "emergency calls only", "3": "radio off"}
var dataStates = map[string]string{"0": "disconnected", "1": "connecting", "2": "connected", "3": "suspended"}

func dumpValue(dump, key string) string {
	for _, l := range strings.Split(dump, "\n") {
		if l = strings.TrimSpace(l); strings.HasPrefix(l, key+"=") {
			return strings.TrimPrefix(l, key+"=")
		}
	}
	return ""
}

func named(names map[string]string, code string) string {
	if n, ok := names[code]; ok {
		return n
	}
	return "unknown"
}

var generations = map[string]string{
	"GPRS": "2G", "EDGE": "2G", "GSM": "2G",
	"UMTS": "3G", "HSDPA": "3G", "HSUPA": "3G", "HSPA": "3G", "TD-SCDMA": "3G", "HSPAP": "3G+", "HSPA+": "3G+",
	"LTE": "4G", "LTE_CA": "4G+", "LTE-CA": "4G+", "NR": "5G",
}

// signalLevel reads Android 4.4's SignalStrength line: field 0 is the 2G/3G level
// (0-31, 99 unknown; dBm = 2*level - 113) and field 8 the LTE RSRP in dBm.
// It returns how many of five bars the level reaches, and the level in dBm.
func signalLevel(line string) (n, dbm int, ok bool) {
	count := func(dbm int, steps [5]int) int {
		n := 0
		for _, s := range steps {
			if dbm >= s {
				n++
			}
		}
		return n
	}
	f := strings.Fields(strings.TrimPrefix(line, "SignalStrength:"))
	if len(f) > 8 {
		if rsrp, err := strconv.Atoi(f[8]); err == nil && rsrp < 0 && rsrp > -141 {
			return count(rsrp, [5]int{-125, -115, -105, -95, -85}), rsrp, true
		}
	}
	if len(f) > 0 {
		if asu, err := strconv.Atoi(f[0]); err == nil && asu >= 0 && asu <= 31 {
			dbm = 2*asu - 113
			return count(dbm, [5]int{-111, -105, -95, -85, -75}), dbm, true
		}
	}
	return 0, 0, false
}

// radioReport is what the stick tells the server about its radio at each sync.
func radioReport(dump, network string) map[string]any {
	f := strings.Fields(dumpValue(dump, "mServiceState"))
	report := map[string]any{"registered": len(f) > 0 && f[0] == "0", "network": strings.TrimSpace(network)}
	if n, dbm, ok := signalLevel(dumpValue(dump, "mSignalStrength")); ok {
		report["bars"], report["dbm"] = n, dbm
	}
	return report
}

// meter returns the bars with the network generation, and the level in dBm.
func meter(line, network string) (short template.HTML, dbm int, ok bool) {
	n, dbm, ok := signalLevel(line)
	if !ok {
		return "", 0, false
	}
	gen := generations[strings.ToUpper(strings.TrimSpace(network))]
	if gen != "" {
		gen = " " + gen
	}
	return template.HTML(bars(n) + gen), dbm, true
}

func signalHTML(line, network string) template.HTML {
	short, dbm, ok := meter(line, network)
	if !ok {
		return "unknown"
	}
	return short + template.HTML(fmt.Sprintf(" · %d dBm", dbm))
}

// headerRadio is the phone-style summary shown beside the page title.
func headerRadio(dump, network string) template.HTML {
	if f := strings.Fields(dumpValue(dump, "mServiceState")); len(f) == 0 || f[0] != "0" {
		return "No service"
	}
	short, _, ok := meter(dumpValue(dump, "mSignalStrength"), network)
	if !ok {
		return ""
	}
	return short
}

var radioCache struct {
	sync.Mutex
	at            time.Time
	dump, network string
}

// radioState reads the radio at most once every 15 seconds: every page shows it.
func radioState() (dump, network string) {
	radioCache.Lock()
	defer radioCache.Unlock()
	if time.Since(radioCache.at) > 15*time.Second {
		radioCache.dump = sh(10*time.Second, "dumpsys telephony.registry")
		radioCache.network = prop("gsm.network.type")
		radioCache.at = time.Now()
	}
	return radioCache.dump, radioCache.network
}

// bars draws a five-step meter with the steps not reached dimmed.
func bars(n int) string {
	glyphs := []rune("▁▃▅▆█")
	return fmt.Sprintf(`<span title="%d of 5 bars">%s<span style="opacity:.25">%s</span></span>`, n, string(glyphs[:n]), string(glyphs[n:]))
}

func radioRows(dump, network string) [][2]any {
	state := "unknown"
	if f := strings.Fields(dumpValue(dump, "mServiceState")); len(f) > 0 {
		state = named(serviceStates, f[0])
	}
	return [][2]any{
		{"Registration", state},
		{"Signal", signalHTML(dumpValue(dump, "mSignalStrength"), network)},
		{"Mobile data", named(dataStates, dumpValue(dump, "mDataConnectionState"))},
	}
}

func stickUptime() string {
	b, _ := os.ReadFile("/proc/uptime")
	f := strings.Fields(string(b))
	if len(f) == 0 {
		return "?"
	}
	secs, _ := strconv.ParseFloat(f[0], 64)
	return (time.Duration(secs) * time.Second).String()
}

var (
	balanceInternet = regexp.MustCompile(`(?i)Internet:\s*([\d.,]+\s*(?:MB|GB))\s+dispon[ií]vel\s+de\s+([\d.,]+\s*(?:MB|GB))`)
	balanceNoCredit = regexp.MustCompile(`(?i)sem\s+saldo`)
	balanceCredit   = regexp.MustCompile(`(?i)saldo[^.\n]{0,60}?(R\$\s*[\d.,]+\d)`)
)

// balanceLine reads the operator's answer to a balance request, e.g.
// "Internet 4861 MB of 5120 MB · no credit". Empty if the text is not one.
func balanceLine(body string) string {
	var parts []string
	if m := balanceInternet.FindStringSubmatch(body); m != nil {
		parts = append(parts, "Internet "+m[1]+" of "+m[2])
	}
	if balanceNoCredit.MatchString(body) {
		parts = append(parts, "no credit")
	} else if m := balanceCredit.FindStringSubmatch(body); m != nil {
		parts = append(parts, "credit "+m[1])
	}
	return strings.Join(parts, " · ")
}

// lastBalance finds the newest balance answer among the messages on the stick.
func lastBalance(msgs []Message, format func(time.Time) string) string {
	var best Message
	line := ""
	for _, m := range msgs {
		if l := balanceLine(m.Body); l != "" && (line == "" || m.When.After(best.When)) {
			best, line = m, l
		}
	}
	if line == "" {
		return "not checked yet"
	}
	return line + " · " + format(best.When)
}
