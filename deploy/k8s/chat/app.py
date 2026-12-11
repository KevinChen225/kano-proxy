#!/usr/bin/env python3
"""chat-demo: the page that shows each answer's route (docs/kubernetes.md § Chat demo page).

Serves index.html, relays chat requests to kano-proxy's `demo` group with the API key from
its Secret (the browser never sees it), sends a burst of sample questions at once on the
page's behalf (/api/burst), and reports the Ollama pods, the worker nodes, the HPA and
whether the load test is running from the Kubernetes API (read-only RBAC in chat.yaml).
Standard library only.
Prompts and answers are never logged.
"""
import http.client
import itertools
import json
import os
import queue
import ssl
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

API_HOST = "api"
API_PORT = 8787
CHAT_PATH = "/g/demo/openai/v1/chat/completions"
MODEL = "chat"
MAX_TOKENS = int(os.environ.get("MAX_TOKENS", "512"))
KEY = os.environ["KANO_API_KEY"]
STATIC = os.path.dirname(os.path.abspath(__file__))

SA = "/var/run/secrets/kubernetes.io/serviceaccount"
K8S = "https://kubernetes.default.svc"
NS = open(f"{SA}/namespace").read().strip()
TLS = ssl.create_default_context(cafile=f"{SA}/ca.crt")
OLLAMA = "labelSelector=app.kubernetes.io%2Fname%3Dollama"
LOADTEST = "labelSelector=app.kubernetes.io%2Fname%3Dloadtest"

# The burst's questions live here, not in the page, so the browser cannot send its own text
# through it. Consecutive bursts take the next ones in turn.
SAMPLES = [
    "Explain Kubernetes in one sentence.", "What is a container? Keep it short.", "What does an autoscaler do?",
    "Why do services need load balancing?", "Explain a Kubernetes pod in one sentence.", "What is self-healing?",
    "What is Ollama?", "What is an API key for?", "What is a rolling update?", "What happens when a server fails?",
    "What is monitoring?", "What is a GPU?",
]
BURST_MAX = 10
_next_sample = itertools.count()
_sample_lock = threading.Lock()


def k8s(path):
    token = open(f"{SA}/token").read().strip()  # re-read: the kubelet rotates it
    req = urllib.request.Request(K8S + path, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, context=TLS, timeout=5) as r:
        return json.load(r)


def millicores(q):
    for suffix, div in (("n", 1e6), ("u", 1e3), ("m", 1)):
        if q.endswith(suffix):
            return float(q[:-1]) / div
    return float(q) * 1000


def cluster():
    nodes = []
    for n in k8s("/api/v1/nodes")["items"]:
        conds = {c["type"]: c["status"] for c in n["status"].get("conditions", [])}
        nodes.append({
            "name": n["metadata"]["name"],
            "role": n["metadata"].get("labels", {}).get("kano-proxy.dev/role", ""),
            "ready": conds.get("Ready") == "True",
            "schedulable": not n["spec"].get("unschedulable", False),
        })
    try:
        usage = k8s(f"/apis/metrics.k8s.io/v1beta1/namespaces/{NS}/pods?{OLLAMA}")["items"]
    except Exception:
        usage = []
    cpu = {u["metadata"]["name"]: round(sum(millicores(c["usage"]["cpu"])
                                            for c in u["containers"] if c["name"] == "ollama"))
           for u in usage}
    pods = []
    for p in k8s(f"/api/v1/namespaces/{NS}/pods?{OLLAMA}")["items"]:
        st = p.get("status", {})
        pods.append({
            "name": p["metadata"]["name"],
            "node": p["spec"].get("nodeName") or "",
            "ready": any(c["type"] == "Ready" and c["status"] == "True" for c in st.get("conditions", [])),
            "terminating": "deletionTimestamp" in p["metadata"],
            "cpu_m": cpu.get(p["metadata"]["name"]),
        })
    hpa = {}
    try:
        h = k8s(f"/apis/autoscaling/v2/namespaces/{NS}/horizontalpodautoscalers/ollama")
        hpa = {"current": h["status"].get("currentReplicas"), "desired": h["status"].get("desiredReplicas"),
               "min": h["spec"].get("minReplicas", 1), "max": h["spec"]["maxReplicas"]}
        for m in h["status"].get("currentMetrics") or []:
            if m.get("type") == "Resource":
                hpa["cpu_pct"] = m["resource"]["current"].get("averageUtilization")
    except Exception:
        pass
    # While k6 runs it holds 8 of the 12 lane slots, so a burst of 10 would not fit.
    load = any(p.get("status", {}).get("phase") == "Running" and "deletionTimestamp" not in p["metadata"]
               for p in k8s(f"/api/v1/namespaces/{NS}/pods?{LOADTEST}")["items"])
    return {"nodes": nodes, "pods": sorted(pods, key=lambda x: (x["node"], x["name"])), "hpa": hpa, "load": load}


def ask_upstream(i, question, out, conns):
    """One burst question: streams it from the API and puts {"i", "ev"} per event on `out`,
    then one {"i", "end"}. An answer counts as finished only with a finish_reason or [DONE]."""
    body = json.dumps({"model": MODEL, "stream": True, "max_tokens": MAX_TOKENS,
                       "messages": [{"role": "user", "content": question}]})
    conn = http.client.HTTPConnection(API_HOST, API_PORT, timeout=600)
    conns.append(conn)
    finished = False
    try:
        conn.request("POST", CHAT_PATH, body=body, headers={
            "Authorization": f"Bearer {KEY}", "Content-Type": "application/json"})
        resp = conn.getresponse()
        if resp.status != 200:
            try:
                err = json.loads(resp.read(65536)).get("error")
                msg = err.get("message") if isinstance(err, dict) else err
            except Exception:
                msg = None
            out.put({"i": i, "end": "error", "msg": msg or f"HTTP {resp.status}"})
            return
        while True:
            line = resp.readline()
            if not line:
                break
            line = line.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                finished = True
                continue
            try:
                ev = json.loads(data)
            except ValueError:
                continue
            choices = ev.get("choices") or [{}]
            if choices[0].get("finish_reason"):
                finished = True
            out.put({"i": i, "ev": ev})
        out.put({"i": i, "end": "done"} if finished
                else {"i": i, "end": "error", "msg": "the answer stopped before it finished"})
    except Exception as e:
        out.put({"i": i, "end": "error", "msg": f"cannot reach the API: {type(e).__name__}"})
    finally:
        conn.close()


class Handler(BaseHTTPRequestHandler):
    server_version = "chat-demo"

    def log_message(self, fmt, *args):  # method, path and status only — never bodies
        if self.path != "/api/cluster":
            print(f"{self.command} {self.path} {args[1] if len(args) > 1 else ''}", flush=True)

    def send_json(self, status, obj):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            body = open(os.path.join(STATIC, "index.html"), "rb").read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/healthz":
            self.send_json(200, {"ok": True})
        elif self.path == "/api/cluster":
            try:
                self.send_json(200, cluster())
            except Exception as e:
                self.send_json(502, {"error": str(e)})
        else:
            self.send_json(404, {"error": "not found"})

    def burst(self):
        """Sends n sample questions at once and streams all n answers back over this one
        connection: a browser opens at most 6 HTTP/1.1 connections to one site, so it cannot
        hold 10 streaming answers open itself. Each event is {"i": k, "ev": <the API's event>};
        each question ends with {"i": k, "end": "done" | "error", "msg"?}; the stream with
        {"all": "done"}."""
        try:
            req = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 1000)) or b"{}")
            n = int(req.get("n", BURST_MAX))
            assert 1 <= n <= BURST_MAX
        except Exception:
            return self.send_json(400, {"error": f"expected {{n: 1..{BURST_MAX}}}"})
        with _sample_lock:
            start = next(_next_sample) * BURST_MAX
        questions = [SAMPLES[(start + k) % len(SAMPLES)] for k in range(n)]

        out, conns = queue.Queue(), []
        for k, q in enumerate(questions):
            threading.Thread(target=ask_upstream, args=(k, q, out, conns), daemon=True).start()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.write_event({"questions": questions})
            left = n
            while left:  # only this thread writes the response
                msg = out.get()
                if "end" in msg:
                    left -= 1
                self.write_event(msg)
            self.write_event({"all": "done"})
        except (BrokenPipeError, ConnectionResetError):
            for c in list(conns):  # the page went away: closing the upstreams cancels them
                c.close()

    def write_event(self, obj):
        self.wfile.write(b"data: " + json.dumps(obj).encode() + b"\n\n")
        self.wfile.flush()

    def do_POST(self):
        if self.path == "/api/burst":
            return self.burst()
        if self.path != "/api/chat":
            return self.send_json(404, {"error": "not found"})
        try:
            req = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 200_000)))
            messages = [{"role": m["role"], "content": str(m["content"])[:4000]}
                        for m in req["messages"][-12:] if m.get("role") in ("user", "assistant")]
            assert messages and messages[-1]["role"] == "user"
        except Exception:
            return self.send_json(400, {"error": "expected {messages: [..., {role: user, content}]}"})

        body = json.dumps({"model": MODEL, "stream": True, "max_tokens": MAX_TOKENS, "messages": messages})
        conn = http.client.HTTPConnection(API_HOST, API_PORT, timeout=600)
        started = False  # once the status line is out, an error can only end the stream
        try:
            conn.request("POST", CHAT_PATH, body=body, headers={
                "Authorization": f"Bearer {KEY}", "Content-Type": "application/json"})
            resp = conn.getresponse()
            self.send_response(resp.status)
            self.send_header("Content-Type", resp.getheader("Content-Type", "text/event-stream"))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            started = True
            while True:  # relay as it arrives, so tokens stream to the page
                chunk = resp.read1(8192)
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    return  # the page went away; closing the upstream connection cancels it
        except Exception as e:
            if started:
                # The upstream broke mid-answer. Closing without the stream's end ([DONE]) is
                # what tells the page the answer failed; a JSON body here would be read as data.
                print(f"relay ended early: {type(e).__name__}", flush=True)
            else:
                try:
                    self.send_json(502, {"error": f"cannot reach the API: {e}"})
                except Exception:
                    pass
        finally:
            conn.close()


if __name__ == "__main__":
    print(f"chat-demo on :8080, relaying to http://{API_HOST}:{API_PORT}{CHAT_PATH}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
