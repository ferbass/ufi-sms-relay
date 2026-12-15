package main

import (
	"html/template"
	"os"
	"testing"
)

const dim = `<span style="opacity:.25">`

func TestRadioRows(t *testing.T) {
	dump := "  mCallState=0\n  mServiceState=0 0 home VIVO VIVO 72410  UMTS HSPA CSS not supported -1 -1 RoamInd=-1 DefRoamInd=-1 EmergOnly=false\n" +
		"  mSignalStrength=SignalStrength: 20 0 -120 -160 -120 -1 -1 99 2147483647 2147483647 2147483647 2147483647 2147483647 gsm|lte\n  mDataConnectionState=2\n"
	got := radioRows(dump, "HSPA")
	want := [][2]any{
		{"Registration", "registered"},
		{"Signal", template.HTML(`<span title="5 of 5 bars">▁▃▅▆█` + dim + `</span></span> 3G · -73 dBm`)},
		{"Mobile data", "connected"},
	}
	for i := range want {
		if got[i] != want[i] {
			t.Errorf("row %d: got %v, want %v", i, got[i], want[i])
		}
	}
}

func TestRadioRowsLTEAndEmpty(t *testing.T) {
	lte := "mServiceState=1 1 home\nmSignalStrength=SignalStrength: 99 0 -120 -160 -120 -1 -1 20 -108 -9 30 2147483647 2147483647 gsm|lte\nmDataConnectionState=0\n"
	got := radioRows(lte, "LTE")
	signal := template.HTML(`<span title="2 of 5 bars">▁▃` + dim + `▅▆█</span></span> 4G · -108 dBm`)
	if got[0][1] != "not registered" || got[1][1] != signal || got[2][1] != "disconnected" {
		t.Errorf("lte: %v", got)
	}
	for _, r := range radioRows("", "") {
		if r[1] != "unknown" && r[1] != template.HTML("unknown") {
			t.Errorf("empty dump: %v", r)
		}
	}
}

func TestHeaderRadio(t *testing.T) {
	sig := "mSignalStrength=SignalStrength: 99 0 -120 -160 -120 -1 -1 20 -90 -9 30 2147483647 2147483647 gsm|lte\n"
	if got := headerRadio("mServiceState=0 0 home\n"+sig, "LTE"); got != template.HTML(`<span title="4 of 5 bars">▁▃▅▆`+dim+`█</span></span> 4G`) {
		t.Errorf("registered: %q", got)
	}
	if got := headerRadio("mServiceState=1 1\n"+sig, "LTE"); got != "No service" {
		t.Errorf("not registered: %q", got)
	}
	if got := headerRadio("", ""); got != "No service" {
		t.Errorf("empty: %q", got)
	}
}

func TestTailFile(t *testing.T) {
	p := t.TempDir() + "/log"
	os.WriteFile(p, []byte("0123456789"), 0o600)
	if got := string(tailFile(p, 4)); got != "6789" {
		t.Errorf("long file: %q", got)
	}
	if got := string(tailFile(p, 100)); got != "0123456789" {
		t.Errorf("short file: %q", got)
	}
}

func TestRadioReport(t *testing.T) {
	dump := "mServiceState=0 0 home\nmSignalStrength=SignalStrength: 99 0 -120 -160 -120 -1 -1 20 -90 -9 30 2147483647 2147483647 gsm|lte\n"
	got := radioReport(dump, "LTE")
	if got["registered"] != true || got["network"] != "LTE" || got["bars"] != 4 || got["dbm"] != -90 {
		t.Errorf("lte: %v", got)
	}
	got = radioReport("", "")
	if _, has := got["bars"]; got["registered"] != false || has {
		t.Errorf("empty: %v", got)
	}
}

func TestCleanIDs(t *testing.T) {
	got := cleanIDs([]string{"12", "x", "-3", "7", "1 OR 1=1", ""})
	if len(got) != 2 || got[0] != "12" || got[1] != "7" {
		t.Errorf("got %v", got)
	}
}

func TestBalanceLine(t *testing.T) {
	vivo := "Vc esta sem saldo disponivel. Recarregue: https://app.vivo/recarga1Internet: 4861 MB disponivel de 5120 MB SMS: ilimitado"
	if got := balanceLine(vivo); got != "Internet 4861 MB of 5120 MB · no credit" {
		t.Errorf("vivo: %q", got)
	}
	if got := balanceLine("Seu saldo e de R$ 12,50."); got != "credit R$ 12,50" {
		t.Errorf("credit: %q", got)
	}
	if got := balanceLine("Seu codigo e 123456"); got != "" {
		t.Errorf("other: %q", got)
	}
}
