"""Blind listening: shuffled, level-matched clips scored in a local page that hides where they come from."""
import json, random, threading, time, webbrowser
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import numpy as np

import bench, measure

FLAGS = ["fino", "estático", "áspero", "embolado", "artificial", "ataque fraco", "sem uso musical"]
PAGE = Path(__file__).with_name("listen.html")


def create(renders, sessions, takes, categories=None, names=None, performance="phrase", seed=None, hidden=()):
    """Writes a new session: every matching render once, plus a quarter of them again to test the listener.
    `hidden` holds the (category, preset) pairs kept for the final check."""
    clips = []
    for take in takes:
        before = len(clips)
        for log in sorted((renders / take).glob(f"*/*/{performance}.json")):
            r = json.loads(log.read_text(encoding="utf-8"))
            failed = any(json.loads(f.read_text(encoding="utf-8"))["error"] for f in log.parent.glob("*.json"))
            if not failed and (r["category"], r["preset"]) not in hidden and (not categories or r["category"] in categories) and (not names or r["preset"] in names):
                clips.append({"take": take, "category": r["category"], "preset": r["preset"], "performance": performance,
                              "state": r["state_sha256"], "repeat": False})
        if len(clips) == before:
            raise SystemExit(f"nothing to listen to in '{take}': render it first")
    order = random.Random(seed)
    order.shuffle(clips)
    for clip in order.sample(clips, max(1, round(len(clips) / 4))):
        # Well after the original where there is room for it, so that it is judged afresh.
        first = min(clips.index(clip) + 4, len(clips))
        clips.insert(order.randrange(first, len(clips) + 1), {**clip, "repeat": True})
    sessions.mkdir(parents=True, exist_ok=True)
    path = sessions / f"{time.strftime('%Y%m%d-%H%M%S')}.json"
    path.write_text(json.dumps({"clips": clips, "answers": {}}, indent=1, ensure_ascii=False), encoding="utf-8")
    return path


def serve(path, renders, port=8765):
    session = json.loads(path.read_text(encoding="utf-8"))
    clips, answers = session["clips"], session["answers"]
    source = lambda c: renders / c["take"] / c["category"] / c["preset"] / f"{c['performance']}.wav"
    for c in clips:
        if json.loads(source(c).with_suffix(".json").read_text(encoding="utf-8"))["state_sha256"] != c["state"]:
            raise SystemExit(f"{c['category']} / {c['preset']} was rendered again with another sound: start a new session")
    saving = threading.Lock()
    # One level for the whole session, low enough that no clip exceeds full scale.
    target = bench.TARGET_LUFS
    for file in {source(c) for c in clips}:
        audio, rate = bench.read_wav(file)
        target = min(target, measure.loudness(audio, rate) - 20 * np.log10(max(1e-6, np.abs(audio).max())) - .1)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, body, kind="application/json", code=200):
            body = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            url = urlsplit(self.path).path
            if url == "/":
                self.reply(PAGE.read_bytes(), "text/html; charset=utf-8")
            elif url == "/session":
                self.reply({"clips": [c["category"] for c in clips], "answers": answers, "flags": FLAGS})
            elif url == "/reveal":
                done = len(answers) == len(clips)
                self.reply([{**c, **answers[str(i)]} for i, c in enumerate(clips)] if done else {"error": "unfinished"}, code=200 if done else 403)
            elif url.startswith("/clip/") and url[6:-4].isdigit() and int(url[6:-4]) < len(clips):
                audio, rate = bench.read_wav(source(clips[int(url[6:-4])]))
                self.reply(bench.wav_bytes(measure.matched(audio, rate, target), rate, 16), "audio/wav")
            else:
                self.reply({"error": "not found"}, code=404)

        def do_POST(self):
            # Only this page may write: a foreign site cannot send JSON here without a preflight, which is refused.
            if self.path != "/score" or self.headers.get("Content-Type") != "application/json":
                return self.reply({"error": "not found"}, code=404)
            try:
                a = json.loads(self.rfile.read(min(int(self.headers["Content-Length"]), 10000)))
            except (TypeError, ValueError):
                a = None
            if not (isinstance(a, dict) and isinstance(a.get("clip"), int) and 0 <= a["clip"] < len(clips) and a.get("score") in (1, 2, 3, 4, 5)):
                return self.reply({"error": "bad answer"}, code=400)
            with saving:
                answers[str(a["clip"])] = {"score": a["score"], "flags": [f for f in FLAGS if f in a.get("flags", [])], "comment": str(a.get("comment", ""))}
                bench.write_json(path, session)
            self.reply({"done": len(answers)})

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def start(work, takes, categories, names, performance, resume, hidden):
    path = resume or create(work / "renders", work / "sessions", takes, categories, names, performance, hidden=hidden)
    server = serve(path, work / "renders")
    url = f"http://127.0.0.1:{server.server_address[1]}"
    print(f"{url}\nScores are kept in {path}. Ctrl+C stops; continue with --resume.")
    webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


def rank_correlation(x, y):
    """Spearman's coefficient, or None when either side does not vary."""
    def ranks(v):
        v = np.asarray(v, float)
        return np.array([((v < a).sum() + (v <= a).sum() - 1) / 2 for a in v])
    a, b = ranks(x), ranks(y)
    if len(a) < 3 or a.std() == 0 or b.std() == 0:
        return None
    return float(np.corrcoef(a, b)[0, 1])


def summary(paths):
    """Mean score per preset and version of its state in each session, its flags, and how far repeated clips were scored apart."""
    presets, gaps = defaultdict(dict), []
    for path in paths:
        session = json.loads(path.read_text(encoding="utf-8"))
        heard = defaultdict(list)
        for i, clip in enumerate(session["clips"]):
            if str(i) in session["answers"]:
                heard[clip["take"], clip["category"], clip["preset"], clip["state"]].append(session["answers"][str(i)])
        for key, answers in heard.items():
            scores = [a["score"] for a in answers]
            presets[key][path.stem] = {"score": sum(scores) / len(scores), "flags": sorted({f for a in answers for f in a["flags"]}),
                                       "comments": [a["comment"] for a in answers if a["comment"]]}
            if len(scores) == 2:
                gaps.append(abs(scores[0] - scores[1]))
    return {"presets": dict(presets), "repeat_gap": sum(gaps) / len(gaps) if gaps else None}


def results(work):
    paths = sorted((work / "sessions").glob("*.json"))
    if not paths:
        raise SystemExit("no listening session yet")
    found = summary(paths)
    for key, sessions in sorted(found["presets"].items(), key=lambda p: (p[0][1], -np.mean([s["score"] for s in p[1].values()]))):
        scores = [s["score"] for s in sessions.values()]
        repeated = [f for f in FLAGS if sum(f in s["flags"] for s in sessions.values()) > 1]
        print(f"{key[1]:6} {key[0]:12} {key[2]:36} {(key[3] or '')[:6]:6} {np.mean(scores):.1f}  ({', '.join(f'{s:.1f}' for s in scores)})"
              + (f"  repeated: {', '.join(repeated)}" if repeated else ""))
        for name, s in sessions.items():
            if s["flags"] or s["comments"]:
                print(f"{'':8}{name}: {', '.join(s['flags'] + s['comments'])}")
    if found["repeat_gap"] is not None:
        print(f"\nThe same clip was scored {found['repeat_gap']:.1f} points apart on average.")
    measured = {(r["take"], r["category"], r["preset"], r["state"]): r["values"] for f in (work / "reports").glob("*.json") for r in json.loads(f.read_text(encoding="utf-8"))}
    both = [(measured[k], np.mean([s["score"] for s in v.values()])) for k, v in found["presets"].items() if k in measured]
    if len(both) >= 8:  # with fewer, chance alone produces strong correlations
        print("\nRank correlation with the scores (near 0: the measurement says little about what was heard):")
        rows = [(m, rank_correlation([v[m] for v, _ in both], [s for _, s in both])) for m in set.intersection(*(set(v) for v, _ in both))]
        for m, r in sorted((x for x in rows if x[1] is not None), key=lambda x: -abs(x[1])):
            print(f"  {r:+.2f}  {m}")
