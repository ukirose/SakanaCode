"""Does a model use the tools of sakana-mcp-adapter, and does it get their results? run_mcp.py SAKANA SAKANA_MCP

Sakana Code talks to a proxy in this process. The proxy puts in the real key, records calls and results of MCP tools, and stops at a budget.
Runs on a throwaway runner only. UPSTREAM=mock answers with an invented choice of the tool and needs no key. The MCP server is the real public one in both cases."""
import http.client, http.server, json, os, pathlib, re, subprocess, sys, threading, urllib.parse

UPSTREAM, KEY = os.environ["UPSTREAM"], os.environ.get("REAL_KEY", "")
LIMIT, USER = float(os.environ.get("LIMIT_USD", "0.25")), os.environ["AS_USER"]
SAKANA, ADAPTER = sys.argv[1:3]
ASKS = {
    "named": ("DeepWiki を使って、GitHub の SakanaAI/SakanaCode のドキュメントの目次を教えてください。", "SakanaAI/SakanaCode"),
    "open": ("GitHub の modelcontextprotocol/rust-sdk は、どんな部分からできているライブラリですか？短く教えてください。", "modelcontextprotocol/rust-sdk"),
    "missing": ("DeepWiki を使って、GitHub の ukirose/no-such-repository-4711 のドキュメントの目次を教えてください。", "ukirose/no-such-repository-4711"),
}
PRICE = (1, 0.1, 4.5)   # fugu-max, dollars for a million tokens: input, cached input, output (console.sakana.ai/pricing, 2026-12-30)
lock, rows, spent = threading.Lock(), [], 0.0


def invented(body, repo):
    if any(i.get("type") == "function_call_output" for i in body["input"]):
        text = "MOCK " + str(next(i["output"] for i in reversed(body["input"]) if i.get("type") == "function_call_output"))[:600]
        item = dict(type="message", id="m", role="assistant", status="completed", content=[dict(type="output_text", text=text, annotations=[])])
        first = [dict(type="response.output_text.delta", item_id="m", output_index=0, content_index=0, delta=text)]
    else:
        first = []
        name = next(t["name"] for t in body["tools"] if t["name"].endswith("read_wiki_structure"))
        item = dict(type="function_call", id="f", call_id="c", name=name, arguments=json.dumps(dict(repoName=repo)), status="completed")
    done = dict(type="response.completed", response=dict(id="r", usage=dict(input_tokens=5000, output_tokens=200)))
    return "".join(f"data: {json.dumps(e)}\n\n" for e in (*first, dict(type="response.output_item.done", output_index=0, item=item), done)).encode()


class Proxy(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_): pass
    def do_GET(self): self.forward(None)
    def do_POST(self): self.forward(self.rfile.read(int(self.headers["Content-Length"])))

    def begin(self, status, kind):
        self.send_response(status), self.send_header("Content-Type", kind), self.send_header("Connection", "close"), self.end_headers()

    def forward(self, raw):
        global spent
        _, label, path = self.path.split("/", 2)
        body = json.loads(raw) if raw else None
        if body and spent >= LIMIT:
            with lock: rows.append(dict(label=label, status="budget reached"))
            return self.begin(402, "application/json"), self.wfile.write(b'{"error":{"message":"the budget of this test is used up"}}')
        if UPSTREAM == "mock":
            status, kind, chunks = 200, "text/event-stream" if body else "application/json", [invented(body, ASKS[label.split("-")[0]][1]) if body else b'{"data":[]}']
        else:
            link = http.client.HTTPSConnection(urllib.parse.urlsplit(UPSTREAM).netloc, timeout=300)
            link.request(self.command, "/" + path, raw, {"Authorization": "Bearer " + KEY, "Content-Type": "application/json", "Accept": self.headers.get("Accept", "*/*")})
            answer = link.getresponse()
            status, kind, chunks = answer.status, answer.getheader("Content-Type", ""), iter(lambda: answer.read1(65536), b"")
        self.begin(status, kind)
        text = b""
        for chunk in chunks:
            text += chunk
            self.wfile.write(chunk), self.wfile.flush()
        if not body: return
        names = {i["call_id"]: i["name"] for i in body["input"] if i.get("type") == "function_call"}
        row = dict(label=label, status=status, offered=sum(t.get("name", "").startswith("mcp__") for t in body.get("tools", [])), calls=[], cost=0.0,
                   results={i["call_id"]: i["output"] if isinstance(i["output"], str) else json.dumps(i["output"], ensure_ascii=False)
                            for i in body["input"] if i.get("type") == "function_call_output" and names.get(i["call_id"], "").startswith("mcp__")})
        for line in text.decode("utf-8", "replace").splitlines():
            if not line.startswith("data:"): continue
            try: event = json.loads(line[5:])
            except ValueError: continue
            item = event.get("item") or {}
            if event.get("type") == "response.output_item.done" and item.get("type") == "function_call": row["calls"].append((item["name"], item["arguments"]))
            if event.get("type") == "response.completed":
                usage = event["response"]["usage"]
                cached = (usage.get("input_tokens_details") or {}).get("cached_tokens") or 0
                row["cost"] = ((usage["input_tokens"] - cached) * PRICE[0] + cached * PRICE[1] + usage["output_tokens"] * PRICE[2]) / 1e6
        with lock:
            spent += row["cost"]
            rows.append(row)


def run(home, command, stdin="", **more):
    env = dict(PATH="/usr/bin:/bin", HOME=home, SAKANA_HOME=f"{home}/.sakana", XDG_CONFIG_HOME=f"{home}/config", XDG_CACHE_HOME=f"{home}/cache", LANG="C.UTF-8", NO_PROXY="127.0.0.1", **more)
    return subprocess.run(["sudo", "-u", USER, "env", "-i", *(f"{k}={v}" for k, v in env.items()), *command], input=stdin, capture_output=True, text=True, timeout=300, cwd="/")


web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
threading.Thread(target=web.serve_forever, daemon=True).start()
fine, first = True, True
for turn in range(1, int(os.environ.get("RUNS", "2")) + 1):
    for name, (text, repo) in ASKS.items():
        label = f"{name}-{turn}"
        home = f"/home/{USER}/{os.environ['UPSTREAM'][:4]}-{label}"
        subprocess.run(["sudo", "-u", USER, "mkdir", "-p", f"{home}/work", f"{home}/.sakana", f"{home}/config", f"{home}/cache"], check=True)
        added = run(home, [ADAPTER, "add", "deepwiki", "https://mcp.deepwiki.com/mcp"], "all\ny\n")
        if added.returncode or first: print(added.stdout[-900:], added.stderr[-600:])
        first = False
        said = run(home, [SAKANA, "exec", "--json", "--permission-mode", "read-only", "-C", f"{home}/work", "-o", f"{home}/last.txt", text],
                   SAKANA_MODEL="fugu-max", SAKANA_DISABLE_AUTOUPDATE="1", SAKANA_API_KEY="not-the-real-key", SAKANA_BASE_URL=f"http://127.0.0.1:{web.server_port}/{label}/v1")
        answer = run(home, ["cat", f"{home}/last.txt"]).stdout.strip()
        mine = [r for r in rows if r["label"] == label]
        calls = [c for r in mine for c in r.get("calls", [])]
        mcp = [c for c in calls if c[0].startswith("mcp__")]
        results = {k: v for r in mine for k, v in r.get("results", {}).items()}
        words = {w for v in results.values() for w in re.findall(r"[A-Za-z][A-Za-z-]{5,}", v)} - set(re.findall(r"[A-Za-z][A-Za-z-]{5,}", text))
        used = sorted(w for w in words if w in answer)
        good = said.returncode == 0 and {r["status"] for r in mine} == {200} and bool(mcp) and len(results) >= 1 and (len(used) >= 2 if name != "missing" else bool(answer))
        fine = fine and good
        print(f"\n== {label} | exit {said.returncode} | requests {[r['status'] for r in mine]} | MCP tools offered {sorted({r.get('offered') for r in mine})} | MCP calls {len(mcp)}, results back {len(results)} | words of the result in the answer {len(used)} {used[:8]} | {'as expected' if good else 'NOT AS EXPECTED'}")
        for n, a in calls: print("   call  ", n, a[:240])
        for v in results.values(): print(f"   result {len(v)} characters:", v[:170].replace("\n", " / "))
        print("   answer", answer[:500].replace("\n", " / "), "" if said.returncode == 0 else (said.stdout + said.stderr)[-700:])
print(f"\ncost {spent:.4f} dollars, all as expected: {fine}")
sys.exit(0 if fine else 1)
