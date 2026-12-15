package main

import (
	"html/template"
	"regexp"
	"strings"
	"time"
)

var linkRe = regexp.MustCompile(`(?i)\b(?:https?://|www\.)[^\s<>"']+`)

// linkify escapes a message and turns the web addresses in it into links.
func linkify(text string) template.HTML {
	var sb strings.Builder
	last := 0
	for _, m := range linkRe.FindAllStringIndex(text, -1) {
		url := strings.TrimRight(text[m[0]:m[1]], ".,;:!?)")
		end := m[0] + len(url)
		href := url
		if !strings.Contains(strings.ToLower(href[:min(8, len(href))]), "://") {
			href = "http://" + href
		}
		sb.WriteString(template.HTMLEscapeString(text[last:m[0]]))
		sb.WriteString(`<a href="` + template.HTMLEscapeString(href) + `" target="_blank" rel="noopener noreferrer">` + template.HTMLEscapeString(url) + `</a>`)
		last = end
	}
	sb.WriteString(template.HTMLEscapeString(text[last:]))
	return template.HTML(sb.String())
}

type pageData struct {
	Host, Tab, Login, Number string
	Operator                 string
	Radio                    template.HTML
	Owner                    bool
	Messages                 []Message
	Sent                     []Sent
	Notice, Problem          string
	Status                   [][2]any
	Version, Server, SyncErr string
	LastSync                 time.Time
}

var page = template.Must(template.New("page").Funcs(template.FuncMap{
	"when": func(t time.Time) string {
		if t.IsZero() {
			return "unknown date"
		}
		return t.In(loc).Format("2006-01-02 15:04")
	},
	"linkify": linkify,
	"ago": func(t time.Time) string {
		if t.IsZero() {
			return "never"
		}
		return time.Since(t).Round(time.Second).String() + " ago"
	},
}).Parse(`<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{.Host}}</title>
<style>
:root{--bg:#f4f5f7;--card:#fff;--ink:#1c1e21;--dim:#6b7280;--line:#e3e5e8;--accent:#2563eb;--bad:#b42318;--good:#18794e}
@media(prefers-color-scheme:dark){:root{--bg:#111315;--card:#1b1e22;--ink:#e7e9ec;--dim:#9aa1ab;--line:#2c3036;--accent:#6ea8ff;--bad:#ff8a80;--good:#5fd39a}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.45 system-ui,sans-serif}
main{max-width:40rem;margin:0 auto;padding:1rem}
h1{font-size:1.15rem;margin:.2rem 0}.top{display:flex;justify-content:space-between;align-items:baseline;gap:.8rem}.radio{font-size:.9rem;white-space:nowrap}.sub{color:var(--dim);font-size:.9rem;margin-bottom:.8rem}
nav{display:flex;gap:.4rem;margin-bottom:1rem}
nav a{flex:1;text-align:center;padding:.6rem;border-radius:.6rem;background:var(--card);border:1px solid var(--line);color:var(--ink);text-decoration:none}
nav a.on{background:var(--accent);border-color:var(--accent);color:#fff}
.card{background:var(--card);border:1px solid var(--line);border-radius:.7rem;padding:.8rem .9rem;margin-bottom:.6rem}
.meta{display:flex;justify-content:space-between;gap:.6rem;color:var(--dim);font-size:.85rem;margin-bottom:.25rem}
.meta b{color:var(--ink)}.body a{color:var(--accent);text-decoration:underline;overflow-wrap:anywhere}.body{white-space:pre-wrap;overflow-wrap:anywhere}
.note{padding:.7rem .9rem;border-radius:.6rem;margin-bottom:.8rem;border:1px solid var(--line);background:var(--card)}
.note.bad{color:var(--bad)}.note.good{color:var(--good)}
label{display:block;font-size:.9rem;color:var(--dim);margin:.6rem 0 .25rem}
.num{display:flex}.num span{padding:.65rem .7rem;border:1px solid var(--line);border-right:0;border-radius:.6rem 0 0 .6rem;background:var(--bg)}
input,textarea{width:100%;padding:.65rem .7rem;font:inherit;color:inherit;background:var(--card);border:1px solid var(--line);border-radius:.6rem}
.num input{border-radius:0 .6rem .6rem 0}
button{margin-top:.8rem;width:100%;padding:.75rem;font:inherit;font-weight:600;color:#fff;background:var(--accent);border:0;border-radius:.6rem}
table{width:100%;border-collapse:collapse}td{padding:.4rem 0;border-bottom:1px solid var(--line);vertical-align:top}td:first-child{color:var(--dim);padding-right:1rem;white-space:nowrap}
.row{display:flex;gap:.6rem;align-items:flex-end;justify-content:space-between}.row form{margin:0;flex:none}
button.trash{margin:0;width:auto;padding:.4rem;background:none;color:var(--dim);border:1px solid var(--line);line-height:0}button.trash:hover{color:var(--bad);border-color:var(--bad)}
.bulk{display:flex;justify-content:space-between;align-items:center;gap:.6rem;margin:0 0 .6rem;color:var(--dim);font-size:.9rem}.bulk button{margin:0;width:auto;padding:.45rem .8rem;background:var(--bad)}.bulk button:disabled{opacity:.35}
.pick,.bulk input{width:1.1rem;height:1.1rem;padding:0;vertical-align:middle}
.bal{margin:0 0 .6rem}.bal button{margin:0;background:none;color:var(--accent);border:1px solid var(--accent)}
.empty{color:var(--dim);text-align:center;padding:2rem 0}
</style></head><body><main>
<div class="top"><h1>{{.Host}}</h1><div class="radio">{{.Operator}} {{.Radio}}</div></div>
<div class="sub">{{if .Number}}{{.Number}} · {{end}}served by the SMS stick itself</div>
<nav>
<a href="/?tab=inbox" class="{{if eq .Tab "inbox"}}on{{end}}">Inbox</a>
<a href="/?tab=send" class="{{if eq .Tab "send"}}on{{end}}">Send</a>
<a href="/?tab=status" class="{{if eq .Tab "status"}}on{{end}}">Status</a>
</nav>
{{if .Problem}}<div class="note bad">{{.Problem}}</div>{{end}}
{{if .Notice}}<div class="note good">{{.Notice}}</div>{{end}}

{{if eq .Tab "inbox"}}
<form method="post" action="/balance" class="bal"><button title="Asks the operator by SMS; the answer arrives in this inbox">Check balance</button></form>
{{if .Messages}}<form id="bulk" method="post" action="/delete-many" class="bulk" onsubmit="return confirm('Delete the selected messages from the stick?')"><label><input type="checkbox" id="all"> Select all</label><button id="go" disabled>Delete selected</button></form>{{end}}
{{range .Messages}}<div class="card"><div class="meta"><b>{{if .ID}}<input type="checkbox" class="pick" form="bulk" name="id" value="{{.ID}}" aria-label="Select message"> {{end}}{{.Sender}}</b><span>{{when .When}}{{if eq .Source "SIM"}} · SIM{{end}}</span></div><div class="row"><div class="body">{{linkify .Body}}</div>{{if .ID}}<form method="post" action="/delete" onsubmit="return confirm('Delete this message from the stick?')"><input type="hidden" name="id" value="{{.ID}}"><button class="trash" title="Delete" aria-label="Delete message"><svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18M8 6V4h8v2M6 6l1 14h10l1-14M10 11v6M14 11v6"/></svg></button></form>{{end}}</div></div>
{{else}}<div class="empty">No messages on the stick.</div>{{end}}
<script>(function(){var all=document.getElementById('all'),go=document.getElementById('go'),boxes=[].slice.call(document.querySelectorAll('.pick'));
function upd(){var n=boxes.filter(function(b){return b.checked}).length;if(go){go.disabled=!n;go.textContent=n?'Delete selected ('+n+')':'Delete selected';all.checked=n&&n===boxes.length}}
if(all){all.onchange=function(){boxes.forEach(function(b){b.checked=all.checked});upd()};boxes.forEach(function(b){b.onchange=upd})}
setInterval(function(){if(!boxes.some(function(b){return b.checked}))location.reload()},30000)})()</script>

{{else if eq .Tab "send"}}
<form method="post" action="/send" class="card">
<label for="r">To (area code and number)</label>
<div class="num"><span>+55</span><input id="r" name="recipient" inputmode="numeric" autocomplete="off" placeholder="11 91234 5678" required></div>
<label for="b">Message</label>
<textarea id="b" name="body" rows="4" maxlength="300" required></textarea>
<button>Send SMS</button>
<div class="sub" style="margin:.6rem 0 0">Sending takes a few seconds; the page answers when the network confirms.</div>
</form>
{{range .Sent}}<div class="card"><div class="meta"><b>{{.To}}</b><span>{{when .When}} · {{if .OK}}sent{{else}}failed{{end}}</span></div><div class="body">{{.Body}}</div>{{if .Error}}<div class="sub" style="margin:.3rem 0 0">{{.Error}}</div>{{end}}</div>{{end}}

{{else}}
<div class="card"><table>
{{range .Status}}<tr><td>{{index . 0}}</td><td>{{index . 1}}</td></tr>{{end}}
<tr><td>Server</td><td>{{if .Server}}{{.Server}}{{else}}not configured{{end}}</td></tr>
<tr><td>Last sync</td><td>{{ago .LastSync}}{{if .SyncErr}} · failing: {{.SyncErr}}{{end}}</td></tr>
</table></div>
{{if .Owner}}<div class="sub"><a href="/admin/log" style="color:var(--accent)">Program log</a> · <a href="/admin/log?old=1" style="color:var(--accent)">previous log</a></div>{{end}}
{{end}}
</main></body></html>`))
