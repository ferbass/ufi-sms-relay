// smsstick runs on the SMS stick itself (stock Android 4.4, root).
//
// It joins the tailnet as its own device (Tailscale's tsnet library, nothing
// else installed), serves the stick's inbox and a send form there, and pushes
// what it receives to the sms-relay server so the shared inbox keeps working
// when the stick is powered from a wall charger with no computer attached.
package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"time"
	_ "time/tzdata" // Android has no zoneinfo where Go looks for it

	_ "golang.org/x/crypto/x509roots/fallback" // the stick's own CA list is from 2014
	"tailscale.com/client/local"
	"tailscale.com/tsnet"
)

var version = "dev" // set at build time

type Config struct {
	Hostname string   `json:"hostname"` // tailnet name, e.g. sms-relay-home
	Server   string   `json:"server"`   // sms-relay base URL on the tailnet; empty = do not sync
	Token    string   `json:"token"`    // shared secret for the server's /stick/sync
	Owners   []string `json:"owners"`   // tailnet logins allowed everything, including updates
	Users    []string `json:"users"`    // tailnet logins allowed to read and send
	Timezone string   `json:"timezone"` // for displayed dates
	Tags     []string `json:"tags"`     // tailnet tags to request, e.g. tag:sms-stick (tagged devices' logins do not expire)
}

const (
	pollEvery      = 20 * time.Second // how often the stick's SMS store is read (local, no data used)
	heartbeatEvery = 5 * time.Minute  // how often the server hears from us when nothing changed
)

var (
	cfg     Config
	dir     string
	loc     = time.UTC
	started = time.Now()
	lc      *local.Client
	httpc   *http.Client

	mu          sync.Mutex // guards everything below
	inboxRaw    string
	simRaw      string
	messages    []Message
	simNumber   string
	lastSync    time.Time
	lastSyncErr string
	sentLog     []Sent
	results     []Result // outcomes of server-queued sends, not yet reported

	sendMu sync.Mutex // one SMS at a time
	wake   = make(chan struct{}, 1)
)

type Message struct {
	ID                   int64 // row in the stick's SMS store (inbox only)
	Sender, Body, Source string
	When                 time.Time
}

type Sent struct {
	To, Body, Error string
	OK              bool
	When            time.Time
}

type Result struct {
	ID    int64  `json:"id"`
	OK    bool   `json:"ok"`
	Error string `json:"error"`
}

// ---- talking to Android ----------------------------------------------------

// sh runs a command line with the stick's shell (am, content and friends are shell scripts).
func sh(timeout time.Duration, cmdline string) string {
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	out, _ := exec.CommandContext(ctx, "/system/bin/sh", "-c", cmdline).CombinedOutput()
	return strings.TrimSpace(strings.ReplaceAll(string(out), "\r", ""))
}

func prop(key string) string { return sh(5*time.Second, "getprop "+key) }

func shellQuote(s string) string { return "'" + strings.ReplaceAll(s, "'", `'\''`) + "'" }

// 'content query' truncates big numbers to 32 bits on these sticks, so the
// timestamps are requested as text. Same queries as the adb collector.
const (
	inboxQuery = `content query --uri content://sms/inbox --projection "address:body:date||'' AS date:date_sent||'' AS date_sent:_id" --sort "date DESC"`
	simQuery   = `content query --uri content://sms/icc --projection "address:body:date_sent||'' AS date_sent"`
)

var (
	rowStart = regexp.MustCompile(`Row: \d+ address=`)
	inboxRow = regexp.MustCompile(`(?s)^(.*?), body=(.*), date=(-?\d*), date_sent=(-?\d*), _id=(\d+)\s*$`)
	idColumn = regexp.MustCompile(`(?m), _id=\d+\s*$`) // the server's parser does not expect it
	simRow   = regexp.MustCompile(`(?s)^(.*?), body=(.*), date_sent=(-?\d*)\s*$`)
	parcelRe = regexp.MustCompile(`'([^']*)'`)
	numberRe = regexp.MustCompile(`^\+?\d{6,15}$`)
)

func parseRows(raw, source string) []Message {
	var out []Message
	idx := rowStart.FindAllStringIndex(raw, -1)
	for i, m := range idx {
		end := len(raw)
		if i+1 < len(idx) {
			end = idx[i+1][0]
		}
		row := strings.TrimSpace(raw[m[1]:end]) // starts right after "address="
		var sender, body, recv, sent, id string
		if g := inboxRow.FindStringSubmatch(row); source == "INBOX" && g != nil {
			sender, body, recv, sent, id = g[1], g[2], g[3], g[4], g[5]
		} else if g := simRow.FindStringSubmatch(row); g != nil {
			sender, body, sent = g[1], g[2], g[3]
		} else {
			continue
		}
		ms := parseInt(sent) // prefer the network's time; fall back to the stick's clock
		if ms <= 0 {
			ms = parseInt(recv)
		}
		msg := Message{ID: parseInt(id), Sender: strings.TrimSpace(sender), Body: strings.TrimSpace(body), Source: source}
		if ms > 0 {
			msg.When = time.UnixMilli(ms)
		}
		out = append(out, msg)
	}
	return out
}

func parseInt(s string) int64 {
	var n int64
	fmt.Sscan(s, &n)
	return n
}

func readPhoneNumber() string {
	for _, code := range []string{"6", "8"} { // getLine1Number, getMsisdn
		var sb strings.Builder
		for _, g := range parcelRe.FindAllStringSubmatch(sh(10*time.Second, "service call iphonesubinfo "+code), -1) {
			sb.WriteString(g[1])
		}
		n := strings.TrimSpace(strings.ReplaceAll(sb.String(), ".", ""))
		if numberRe.MatchString(n) {
			return n
		}
	}
	return ""
}

// sendSMS asks the stock Mms app to send (the telephony service refuses direct
// calls from root), then watches the SMS store for the outcome.
func sendSMS(to, body string) error {
	sendMu.Lock()
	defer sendMu.Unlock()
	out := sh(20*time.Second, "am startservice --user 0 -n com.android.mms/.ui.NoConfirmationSendService "+
		"-a android.intent.action.RESPOND_VIA_MESSAGE -d sms:"+to+" --es android.intent.extra.TEXT "+shellQuote(body))
	if !strings.Contains(out, "Starting service") || strings.Contains(out, "Error") {
		if out == "" {
			out = "no response from the stick"
		}
		return fmt.Errorf("%.300s", out)
	}
	query := `content query --uri content://sms --projection address:body:type --where "type!=1" --sort "_id DESC LIMIT 5"`
	for i := 0; i < 10; i++ {
		time.Sleep(2 * time.Second)
		for _, row := range strings.Split(sh(15*time.Second, query), "Row: ")[1:] {
			row = strings.TrimSpace(row)
			if strings.Contains(row, "address="+to+",") && strings.Contains(row, "body="+body+", type=") {
				if strings.HasSuffix(row, "type=2") {
					return nil
				}
				if strings.HasSuffix(row, "type=5") {
					return fmt.Errorf("the network rejected the message (no credit or no signal?)")
				}
			}
		}
	}
	return fmt.Errorf("the stick did not confirm sending within 20 seconds")
}

const countryCode = "55"

// normalizeRecipient turns what was typed into +55 plus area code and number.
func normalizeRecipient(raw string) string {
	digits := regexp.MustCompile(`\D`).ReplaceAllString(raw, "")
	if strings.HasPrefix(digits, countryCode) && (len(digits) == 12 || len(digits) == 13) {
		digits = digits[len(countryCode):]
	}
	if len(digits) != 10 && len(digits) != 11 {
		return ""
	}
	return "+" + countryCode + digits
}

// ---- reading the stick and syncing with the server -------------------------

// Reading the SMS stored on the SIM card makes the modem read every record of
// the card's SMS file, which is slow and keeps the card busy. Incoming SMS land
// in the inbox, not on the SIM, so the SIM is read once at start and then rarely.
const simReadEvery = time.Hour

var simReadAt time.Time

func simDue(now time.Time) bool {
	if !simReadAt.IsZero() && now.Sub(simReadAt) < simReadEvery {
		return false
	}
	simReadAt = now
	return true
}

func poll() (changed bool) {
	in := sh(30*time.Second, inboxQuery)
	mu.Lock()
	sim := simRaw
	mu.Unlock()
	if simDue(time.Now()) {
		sim = sh(30*time.Second, simQuery)
	}
	msgs := append(parseRows(in, "INBOX"), parseRows(sim, "SIM")...)
	mu.Lock()
	defer mu.Unlock()
	changed = in != inboxRaw || sim != simRaw
	inboxRaw, simRaw, messages = in, sim, msgs
	return changed
}

func syncWithServer() {
	if cfg.Server == "" {
		return
	}
	dump, network := radioState()
	mu.Lock()
	reporting := len(results)
	payload := map[string]any{
		"serial": prop("ro.serialno"), "version": version,
		"inbox": idColumn.ReplaceAllString(inboxRaw, ""), "sim": simRaw,
		"number": simNumber, "operator": prop("gsm.sim.operator.alpha"), "network": prop("gsm.network.type"),
		"radio":   radioReport(dump, network),
		"results": results,
	}
	mu.Unlock()
	body, _ := json.Marshal(payload)
	req, _ := http.NewRequest("POST", strings.TrimRight(cfg.Server, "/")+"/stick/sync", bytes.NewReader(body))
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Authorization", "Bearer "+cfg.Token)
	resp, err := httpc.Do(req)
	var reply struct {
		Outbox []struct {
			ID        int64
			Recipient string
			Body      string
		} `json:"outbox"`
	}
	if err == nil {
		defer resp.Body.Close()
		if resp.StatusCode != 200 {
			err = fmt.Errorf("server answered %s", resp.Status)
		} else {
			err = json.NewDecoder(resp.Body).Decode(&reply)
		}
	}
	mu.Lock()
	if err != nil {
		lastSyncErr = err.Error()
		mu.Unlock()
		log.Printf("sync failed: %v", err)
		return
	}
	lastSync, lastSyncErr = time.Now(), ""
	results = results[reporting:]
	mu.Unlock()

	// Messages queued on the server's Send tab for this stick
	for _, o := range reply.Outbox {
		err := sendSMS(o.Recipient, o.Body)
		r := Result{ID: o.ID, OK: err == nil}
		if err != nil {
			r.Error = err.Error()
		}
		log.Printf("server-queued SMS %d: ok=%v %s", o.ID, r.OK, r.Error)
		mu.Lock()
		results = append(results, r)
		mu.Unlock()
	}
	if len(reply.Outbox) > 0 {
		kick()
	}
}

func kick() {
	select {
	case wake <- struct{}{}:
	default:
	}
}

func loop() {
	var lastNumberCheck time.Time
	for {
		if time.Since(lastNumberCheck) > heartbeatEvery {
			lastNumberCheck = time.Now()
			if n := readPhoneNumber(); n != "" {
				mu.Lock()
				simNumber = n
				mu.Unlock()
			}
		}
		changed := poll()
		mu.Lock()
		due := changed || len(results) > 0 || time.Since(lastSync) > heartbeatEvery
		if lastSyncErr != "" && time.Since(lastSync) > time.Minute {
			due = true // retry a failed sync on every poll
		}
		mu.Unlock()
		if due {
			syncWithServer()
		}
		select {
		case <-wake:
		case <-time.After(pollEvery):
		}
	}
}

// ---- web pages (tailnet only) ----------------------------------------------

type ctxKey int

const loginKey ctxKey = 0

func in(list []string, s string) bool {
	for _, v := range list {
		if strings.EqualFold(v, s) {
			return true
		}
	}
	return false
}

// guard lets a request through only if Tailscale says it comes from an allowed login.
func guard(ownerOnly bool, next http.HandlerFunc) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		who, err := lc.WhoIs(r.Context(), r.RemoteAddr)
		login := ""
		if err == nil && who.UserProfile != nil {
			login = who.UserProfile.LoginName
		}
		if !(in(cfg.Owners, login) || (!ownerOnly && in(cfg.Users, login))) {
			log.Printf("refused %s %s from %q", r.Method, r.URL.Path, login)
			http.Error(w, "This tailnet login is not allowed to use this stick.", http.StatusForbidden)
			return
		}
		next(w, r.WithContext(context.WithValue(r.Context(), loginKey, login)))
	}
}

func handleIndex(w http.ResponseWriter, r *http.Request) {
	if r.URL.Path != "/" {
		http.NotFound(w, r)
		return
	}
	login, _ := r.Context().Value(loginKey).(string)
	mu.Lock()
	data := pageData{
		Host: cfg.Hostname, Tab: r.URL.Query().Get("tab"), Login: login, Owner: in(cfg.Owners, login),
		Number: simNumber, Messages: append([]Message(nil), messages...), Sent: append([]Sent(nil), sentLog...),
		Notice: r.URL.Query().Get("notice"), Problem: r.URL.Query().Get("problem"),
		Version: version, Server: cfg.Server, LastSync: lastSync, SyncErr: lastSyncErr,
	}
	mu.Unlock()
	if data.Tab == "" {
		data.Tab = "inbox"
	}
	dump, network := radioState()
	data.Operator, data.Radio = prop("gsm.operator.alpha"), headerRadio(dump, network)
	if data.Tab == "status" {
		data.Status = [][2]any{
			{"Stick", prop("ro.serialno")},
			{"Number", data.Number},
			{"Operator", prop("gsm.sim.operator.alpha")},
			{"Network", prop("gsm.network.type")},
			{"SIM state", prop("gsm.sim.state")},
		}
		data.Status = append(data.Status, radioRows(dump, network)...)
		data.Status = append(data.Status, [][2]any{
			{"Roaming", prop("gsm.operator.isroaming")},
			{"Stick uptime", stickUptime()},
		}...)
		data.Status = append(data.Status, [2]any{"Balance", lastBalance(data.Messages, func(t time.Time) string {
			if t.IsZero() {
				return "date unknown"
			}
			return t.In(loc).Format("2006-01-02 15:04")
		})})
		data.Status = append(data.Status, dropRows(func(t time.Time) string { return t.In(loc).Format("2006-01-02 15:04") })...)
		data.Status = append(data.Status, powerRows()...)
		data.Status = append(data.Status, [][2]any{
			{"Program version", version},
			{"Program uptime", time.Since(started).Round(time.Second).String()},
			{"Program memory", procLine("/proc/self/status", "VmRSS:")},
			{"Stick free memory", procLine("/proc/meminfo", "MemFree:")},
			{"Stick time", time.Now().In(loc).Format("2006-01-02 15:04:05 MST")},
			{"Signed in as", login},
		}...)
	}
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	if err := page.Execute(w, data); err != nil {
		log.Printf("page: %v", err)
	}
}

func procLine(file, prefix string) string {
	b, _ := os.ReadFile(file)
	for _, l := range strings.Split(string(b), "\n") {
		if strings.HasPrefix(l, prefix) {
			return strings.Join(strings.Fields(l)[1:], " ")
		}
	}
	return "?"
}

// Vivo answers a free SMS with the word "Saldo" to 8000 with the prepaid balance, by SMS.
const (
	balanceNumber = "8000"
	balanceText   = "Saldo"
)

// handleBalance asks the operator for the SIM's balance; the answer arrives in the inbox.
func handleBalance(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		http.Redirect(w, r, "/", http.StatusSeeOther)
		return
	}
	err := sendSMS(balanceNumber, balanceText)
	login, _ := r.Context().Value(loginKey).(string)
	log.Printf("balance request by %s: ok=%v", login, err == nil)
	recordSent(Sent{To: balanceNumber, Body: balanceText, OK: err == nil, When: time.Now()}, err)
	if err != nil {
		http.Redirect(w, r, "/?problem="+urlEscape("Balance request not confirmed: "+err.Error()), http.StatusSeeOther)
		return
	}
	http.Redirect(w, r, "/?notice="+urlEscape("Balance requested. The operator's answer will appear here shortly."), http.StatusSeeOther)
}

func recordSent(s Sent, err error) {
	if err != nil {
		s.Error = err.Error()
	}
	mu.Lock()
	sentLog = append([]Sent{s}, sentLog...)
	if len(sentLog) > 30 {
		sentLog = sentLog[:30]
	}
	saveSentLog()
	mu.Unlock()
}

func handleSend(w http.ResponseWriter, r *http.Request) {
	back := func(kind, text string) {
		http.Redirect(w, r, "/?tab=send&"+kind+"="+urlEscape(text), http.StatusSeeOther)
	}
	if r.Method != http.MethodPost {
		back("problem", "Use the form to send.")
		return
	}
	to := normalizeRecipient(r.FormValue("recipient"))
	body := strings.TrimSpace(r.FormValue("body"))
	switch {
	case to == "":
		back("problem", "Enter the area code and number (10 or 11 digits).")
		return
	case body == "" || len([]rune(body)) > 300:
		back("problem", "Write a message of up to 300 characters.")
		return
	}
	err := sendSMS(to, body)
	login, _ := r.Context().Value(loginKey).(string)
	log.Printf("SMS to %s by %s: ok=%v %v", to, login, err == nil, err)
	recordSent(Sent{To: to, Body: body, OK: err == nil, When: time.Now()}, err)
	if err != nil {
		back("problem", "Not sent: "+err.Error())
		return
	}
	back("notice", "Sent to "+to+".")
}

// handleDelete removes one received message from the stick's SMS store for good.
// A copy already synced to the server stays there until deleted on the server.
// handleDeleteMany deletes the received messages whose ids were ticked on the inbox.
func handleDeleteMany(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost || r.ParseForm() != nil {
		http.Redirect(w, r, "/", http.StatusSeeOther)
		return
	}
	ids := cleanIDs(r.Form["id"])
	if len(ids) == 0 {
		http.Redirect(w, r, "/", http.StatusSeeOther)
		return
	}
	sh(30*time.Second, fmt.Sprintf(`content delete --uri content://sms --where "_id IN (%s) AND type=1"`, strings.Join(ids, ",")))
	login, _ := r.Context().Value(loginKey).(string)
	log.Printf("%d messages deleted by %s: %s", len(ids), login, strings.Join(ids, ","))
	poll()
	http.Redirect(w, r, "/?notice="+urlEscape(fmt.Sprintf("%d messages deleted from the stick.", len(ids))), http.StatusSeeOther)
}

// cleanIDs keeps the positive whole numbers, at most 200 of them.
func cleanIDs(raw []string) []string {
	var ids []string
	for _, v := range raw {
		if id, err := strconv.ParseInt(v, 10, 64); err == nil && id > 0 && len(ids) < 200 {
			ids = append(ids, fmt.Sprint(id))
		}
	}
	return ids
}

func handleDelete(w http.ResponseWriter, r *http.Request) {
	id := parseInt(r.FormValue("id"))
	if r.Method != http.MethodPost || id <= 0 {
		http.Redirect(w, r, "/", http.StatusSeeOther)
		return
	}
	sh(20*time.Second, fmt.Sprintf(`content delete --uri content://sms --where "_id=%d AND type=1"`, id))
	login, _ := r.Context().Value(loginKey).(string)
	log.Printf("message %d deleted by %s", id, login)
	poll()
	http.Redirect(w, r, "/?notice="+urlEscape("Message deleted from the stick."), http.StatusSeeOther)
}

func urlEscape(s string) string {
	return strings.NewReplacer("%", "%25", " ", "%20", "&", "%26", "+", "%2B", "#", "%23", "?", "%3F").Replace(s)
}

func saveSentLog() { // caller holds mu
	b, _ := json.Marshal(sentLog)
	os.WriteFile(filepath.Join(dir, "sent.json"), b, 0600)
}

// handleUpdate receives a new build of this program over the tailnet. The
// launcher script swaps it in on restart and falls back to the previous build
// if the new one keeps exiting.
func handleUpdate(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		http.Error(w, "POST the new program", http.StatusMethodNotAllowed)
		return
	}
	want := strings.ToLower(r.Header.Get("X-Sha256"))
	tmp := filepath.Join(dir, "smsstick.upload")
	f, err := os.OpenFile(tmp, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0755)
	if err != nil {
		http.Error(w, err.Error(), http.StatusInternalServerError)
		return
	}
	h := sha256.New()
	n, err := io.Copy(io.MultiWriter(f, h), http.MaxBytesReader(w, r.Body, 64<<20))
	f.Close()
	got := hex.EncodeToString(h.Sum(nil))
	if err != nil || n < 1<<20 || subtle.ConstantTimeCompare([]byte(got), []byte(want)) != 1 {
		os.Remove(tmp)
		http.Error(w, fmt.Sprintf("upload rejected: %d bytes, sha256 %s, error %v", n, got, err), http.StatusBadRequest)
		return
	}
	if err := os.Rename(tmp, filepath.Join(dir, "smsstick.new")); err != nil {
		http.Error(w, err.Error(), http.StatusInternalServerError)
		return
	}
	log.Printf("update received (%d bytes, %s); restarting", n, got)
	fmt.Fprintf(w, "ok: %d bytes received, restarting (was version %s)\n", n, version)
	go func() { time.Sleep(time.Second); os.Exit(0) }()
}

// handleLog shows the end of the program's log, or of the previous one with ?old=1.
// The launcher starts a new log at 1 MB and keeps one old file.
func handleLog(w http.ResponseWriter, r *http.Request) {
	name := "log"
	if r.URL.Query().Get("old") != "" {
		name = "log.1"
	}
	w.Header().Set("Content-Type", "text/plain; charset=utf-8")
	w.Write(tailFile(filepath.Join(dir, name), 256<<10))
}

func tailFile(path string, max int64) []byte {
	f, err := os.Open(path)
	if err != nil {
		return []byte(err.Error() + "\n")
	}
	defer f.Close()
	if st, err := f.Stat(); err == nil && st.Size() > max {
		f.Seek(-max, io.SeekEnd)
	}
	b, _ := io.ReadAll(f)
	return b
}

func main() {
	log.SetFlags(log.Ldate | log.Ltime)
	exe, _ := os.Executable()
	dir = filepath.Dir(exe)
	b, err := os.ReadFile(filepath.Join(dir, "config.json"))
	if err == nil {
		err = json.Unmarshal(b, &cfg)
	}
	if err != nil || cfg.Hostname == "" {
		log.Fatalf("config.json next to the program is missing or invalid: %v", err)
	}
	if l, err := time.LoadLocation(cfg.Timezone); err == nil && cfg.Timezone != "" {
		loc = l
	}
	if b, err := os.ReadFile(filepath.Join(dir, "sent.json")); err == nil {
		json.Unmarshal(b, &sentLog)
	}
	log.Printf("smsstick %s starting as %s, stick up %s", version, cfg.Hostname, stickUptime())

	srv := &tsnet.Server{
		Hostname:      cfg.Hostname,
		Dir:           filepath.Join(dir, "tsstate"),
		AdvertiseTags: cfg.Tags,
		UserLogf:      log.Printf,
		Logf:          func(string, ...any) {},
	}
	defer srv.Close()
	st, err := srv.Up(context.Background())
	if err != nil {
		log.Fatalf("could not join the tailnet: %v", err)
	}
	log.Printf("on the tailnet as %v", st.TailscaleIPs)
	if lc, err = srv.LocalClient(); err != nil {
		log.Fatal(err)
	}
	httpc = srv.HTTPClient()
	httpc.Timeout = 45 * time.Second

	go loop()
	go watchRail()
	go watchDrops()

	mux := http.NewServeMux()
	mux.HandleFunc("/", guard(false, handleIndex))
	mux.HandleFunc("/send", guard(false, handleSend))
	mux.HandleFunc("/delete", guard(false, handleDelete))
	mux.HandleFunc("/delete-many", guard(false, handleDeleteMany))
	mux.HandleFunc("/balance", guard(false, handleBalance))
	mux.HandleFunc("/admin/update", guard(true, handleUpdate))
	mux.HandleFunc("/admin/log", guard(true, handleLog))
	mux.HandleFunc("/healthz", func(w http.ResponseWriter, r *http.Request) { fmt.Fprintln(w, "ok", version) })

	if ln, err := srv.ListenTLS("tcp", ":443"); err != nil {
		log.Printf("HTTPS not available: %v", err)
	} else {
		go func() { log.Printf("https server stopped: %v", http.Serve(ln, mux)) }()
	}
	ln, err := srv.Listen("tcp", ":80")
	if err != nil {
		log.Fatal(err)
	}
	log.Fatal(http.Serve(ln, mux))
}
