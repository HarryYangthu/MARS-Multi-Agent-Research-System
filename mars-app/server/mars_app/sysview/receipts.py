"""Resolve recorded message and handoff slices. No API calls, model calls or app writes."""

import json
import re
import time
from collections import Counter, defaultdict
from pathlib import Path

J = json.JSONDecoder()


def lines(path):
    with path.open(encoding="utf-8") as stream:
        yield from stream


def get(p, default=None):
    try:
        return json.loads(p.read_text(encoding="utf8")) if p.is_file() and not p.is_symlink() else default
    except (OSError, ValueError):
        return default


def dump(x):
    return x if isinstance(x, str) else json.dumps(x, ensure_ascii=False, indent=2)


def decode(s):
    if not isinstance(s, str):
        return s
    try:
        return json.loads(s)
    except (ValueError, TypeError):
        return None


def metric_object(raw):
    if not isinstance(raw, str):
        return {}
    found = []
    for line in raw.splitlines():
        if line.lstrip().startswith("{"):
            obj, frag = val(line)
            if isinstance(obj, dict) and obj.get("metrics") and obj.get("ok") is not False:
                found.append(obj)
    if len(found) == 1:
        return found[0]
    return decode(raw) or {}


def val(raw):
    try:
        raw = raw.lstrip()
        ob, n = J.raw_decode(raw)
        return ob, raw[:n]
    except (ValueError, AttributeError):
        return None, ""


def parts(s):
    s = s.lstrip()
    if not s.startswith("["):
        return
    s = s[1:]
    while s:
        item, raw = val(s)
        if not raw:
            return
        yield item, raw
        s = s.lstrip()[len(raw) :].lstrip()
        if not s.startswith(","):
            return
        s = s[1:]


def section(s, title):
    m = re.search(r"(?m)^#{1,3} " + re.escape(title) + r"[ \t]*\r?\n", s)
    if not m:
        return ""
    return re.split(r"\n#{1,3} ", s[m.end() :], 1)[0].strip()


def received_task(text):
    """Keep the exact fragment of a coding client's markdown or direct-patch JSON request."""
    section_text = section(text, "This iteration's task")
    if section_text:
        return val(section_text)
    payload = decode(text)
    if isinstance(payload, dict) and payload.get("mode") in ("implement", "repair", "optimize"):
        for marker in re.finditer(r'"task"\s*:\s*', text):
            value, fragment = val(text[marker.end():])
            if isinstance(value, dict) and value == payload.get("task"):
                return value, fragment
    return None, ""


def ftime(ts):
    try:
        return time.strftime("%H:%M:%S", time.localtime(float(ts)))
    except (ValueError, TypeError):
        return ""


def block(label, s):
    return {"label": label, "text": dump(s)}


def blocks(msgs):
    result = []
    for idx, m in enumerate(msgs):
        typ = m.get("role", "")
        content = m.get("content")
        if isinstance(content, str) and set(m).issubset({"role", "content"}):
            s = content
        else:
            s = dump(m)
        result.append(block(str(idx + 1).zfill(2) + "  ·  " + typ, s))
    return result


def eqkey(a, b):
    return isinstance(a, dict) and isinstance(b, dict) and bool(a) and all(b.get(k) == v for k, v in a.items())


def entry_source(e):
    k = e.get("kind", "")
    i = e.get("id", "")
    if i == "current_call":
        return ""
    if i.startswith("director:project"):
        return "project"
    if i.startswith(("director:tool:", "director:task:")):
        return "kernel"
    if k.startswith("memory_library"):
        return "memlib"
    if k in (
        "frontier",
        "parent_card",
        "family_history",
        "failed_attempt",
        "insight",
        "pending_insight",
    ) or i.startswith("memory:"):
        return "memory"
    if k == "negative_index":
        return "memory"
    if k == "evidence_table":
        return "artifacts"
    if k == "literature" or i.startswith(("source:", "reading:")):
        return "literature"
    return {
        "contract": "contract",
        "skill": "skills",
        "user_note": "notes",
        "project_material": "material",
        "current_evidence": "artifacts",
        "gate_feedback": "artifacts",
    }.get(k, "")


NAMES = {
    "analyze": "问题分析",
    "research": "外部调研",
    "rtools": "检索与核验",
    "propose": "独立提案",
    "critique": "质询",
    "revise": "修订",
    "judge": "预测与评判",
    "approval": "路线审批",
    "coder": "编码",
    "ctools": "工具调用",
    "checks": "检查门",
    "pretrain": "预训练检查",
    "evaluate": "评测",
    "decide": "决策",
    "change": "生成改动",
    "distill": "记忆整理",
    "finish": "确认结论",
    "start": "启动",
    "discuss": "研究前讨论",
    "pretest": "小测",
    "refine": "方案细化",
    "director": "主控",
    "ctxsum": "摘要",
}
PRODUCTS = {
    "minutes": "discuss",
    "analysis": "analyze",
    "cards": "research",
    "proposals": "propose",
    "critiques": "critique",
    "revisions": "revise",
    "ranking": "judge",
    "pretestres": "pretest",
    "handoff": "approval",
    "diff": "coder",
    "checkres": "checks",
    "pretrainres": "pretrain",
    "readings": "evaluate",
    "decision": "decide",
    "nextchange": "change",
    "insights": "distill",
    "report": "finish",
}
TITLES = {
    "screen": "筛选",
    "card": "制卡",
    "draft": "草稿",
    "part1": "分段 1",
    "part2": "分段 2",
    "peer": "同行",
    "reviewer": "审稿人",
    "strong": "strong",
    "fast": "fast",
    "replace": "整体替换",
    "gateway": "编码",
    "sources": "检索",
    "fetch": "抓取",
    "queue": "排队",
}
HEADS = {
    "baseline": ["基线事实", "基线事实（程序实测）", "基线实测"],
    "project": [
        "领域说明（项目提供）",
        "指标定义",
        "可编辑配置范围",
        "基线代码",
        "基线代码（项目指定的关键文件）",
    ],
    "material": [
        "项目背景与历史结论",
        "项目背景与历史结论（必须遵守）",
        "项目背景与历史结论（必须遵守其中的原则与禁区）",
    ],
    "userprop": ["用户方案", "用户提供的方案", "用户给出的方案"],
    "artifacts": [
        "问题分析",
        "调研问题",
        "本轮收到的质询",
        "待质询的方案",
        "你的原方案",
        "修订后的方案",
        "This iteration's task",
    ],
}


def class_title(tag):
    key = tag.split(":")[0].split(".")[-1]
    title = TITLES.get(key, "")
    if "predict." in tag:
        title = "预测 " + title
    if ".repair" in tag or ":repair" in tag:
        title = (title + " 修复").strip()
    return title


class Run:
    def __init__(self, run, trace, *, root, receipt, discussion=None, live=(), archived=False):
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,159}", run) or ".." in run:
            raise ValueError
        self.root = Path(root).resolve()
        self.dir = self.root / run
        self.file = self.dir / "llm_calls.jsonl"
        if self.dir.is_symlink() or self.file.is_symlink():
            raise ValueError("Invalid run path")
        self.receipt = receipt
        self.discussion = discussion
        self.archived = archived
        self.live = {}
        self.loaded = set()
        self.loading = {}
        self.packed = {}
        self.items = {}
        self.by = defaultdict(list)
        self.meta = {}
        self.links = defaultdict(list)
        self.raw = {}
        self.where = {}
        self.fragments = defaultdict(dict)
        self.sourceids = defaultdict(list)
        self.inputs = {}
        self.entries = {}
        self.pids = {}
        self.toolevents = {}
        self.calls = []
        self.art = {}
        self.count = Counter()
        self.real = {}
        self.timemap = {}
        self.detail = {}
        self.s1 = self.dir / "step1/r0"
        self.approvals = get(self.dir / "approvals.json", {})
        self.a = get(self.s1 / "analysis.json", {})
        self.props = {r["proposal"]["id"]: r["proposal"] for r in get(self.s1 / "proposals.json", [])}
        self.debate = {r["proposal"]["id"]: r for r in get(self.s1 / "debate.json", [])}
        self.revised = get(self.s1 / "revisions.json", {})
        self.ranking = get(self.s1 / "ranking.json", [])
        self.handoff = get(self.s1 / "handoff.json", [])
        self.judgements = get(self.s1 / "judgements.json", {})
        self.load(trace)
        self.extra()
        self.imported_handoff(trace.get("markers", []))
        if not archived:
            self.director()
        self.live_calls(live)
        self.branch()
        self.handoffs()
        self.program()
        self.catalogue = self.menu()
        self.raw = {}
        self.inputs = {}
        self.art = {}
        self.entries = {}

    def register(self, k, node, label, ts=0, idx=None, act=None):
        self.items[k] = {
            "key": k,
            "node": node,
            "label": label,
            "t": ftime(ts),
            "i": idx,
            "act": act,
        }
        self.by[node].append(k)

    def load(self, trace):
        order = 0
        model = {}
        for t in trace["items"]:
            if t["kind"] in ["llm", "fail"]:
                order += 1
                model[t.get("i")] = (order, t)
            elif t.get("act") and re.fullmatch("activity-[0-9a-f]+", t["act"]):
                path = self.dir / "activity" / (t["act"] + ".json")
                a = get(path, {})
                if not a:
                    continue
                node = t["node"]
                key = "a" + t["act"].split("-")[1]
                tip = a.get("tag") or ""
                args = a.get("inputs") or {}
                z = t.get("label") or ""
                if node == "ctools":
                    z = (a.get("output") or {}).get("toolName", "") if isinstance(a.get("output"), dict) else ""
                elif node == "rtools":
                    z = class_title(tip) or "检索"
                elif node in ["evaluate", "checks"]:
                    z = (
                        (args.get("check") or args.get("dataset") or tip.split(".")[-1])
                        if isinstance(args, dict)
                        else tip
                    )
                num = len(self.by[node]) + 1
                self.register(
                    key,
                    node,
                    " · ".join(
                        map(
                            str,
                            filter(
                                None,
                                [
                                    "第 " + str(num) + " 次",
                                    a.get("family"),
                                    ("轮 " + str(a["iteration"])) if a.get("iteration") else "",
                                    z[:34],
                                ],
                            ),
                        )
                    ),
                    t["ts"],
                    act=t["act"],
                )
                self.where[key] = (path, None)
                self.meta[key] = dict(
                    ts=t["ts"],
                    tag=tip,
                    family=a.get("family"),
                    iteration=a.get("iteration"),
                )
                if node == "ctools":
                    tid = a.get("output", {}).get("toolCallId") if isinstance(a.get("output"), dict) else None
                    if tid:
                        self.toolevents[tid] = key
                else:
                    self.raw[key] = a
        if not self.file.is_file():
            return
        with open(self.file, "rb") as f:
            i = -1
            while True:
                offset = f.tell()
                line = f.readline()
                if not line:
                    break
                i += 1
                if i not in model:
                    continue
                n, t = model[i]
                c = decode(line.decode("utf-8"))
                if not isinstance(c, dict) or not c.get("tag"):
                    continue
                man = self.restore(self.dir, c)
                if not c.get("prompt"):
                    continue
                key = "m" + str(i)
                node = t["node"]
                tag = c["tag"]
                msgs = c["prompt"]
                if man.get("messages") == msgs:
                    self.count["verified"] += 1
                else:
                    self.count["unverified"] += 1
                    man = {}
                self.count["models"] += 1
                label = " · ".join(
                    str(v)
                    for v in [
                        "#" + str(n),
                        t.get("family") or t.get("inst"),
                        ("轮 " + str(t["iteration"])) if t.get("iteration") else None,
                        class_title(tag),
                    ]
                    if v
                )
                self.register(key, node, label, t["ts"], idx=i)
                self.where[key] = (self.file, offset)
                self.meta[key] = {k: c.get(k) for k in ("family", "iteration", "tag", "call_id", "seconds")}
                self.meta[key]["ts"] = t["ts"]
                self.calls.append(key)
                if node != "coder":
                    self.raw[key] = c
                self.sources(key, msgs, man)
        self.calls.sort(key=lambda k: self.meta[k]["ts"])

    def restore(self, folder, c):
        # Recent logs store messages once, in a digest-checked context receipt.
        man = self.receipt(self.root.parent, c, folder)
        if isinstance(c.get("prompt"), str) and not c.get("input_sha256"):
            c["prompt"] = [{"content": c["prompt"]}] if c["prompt"] else []
        if c.get("input_sha256"):
            if not man.get("messages") or ("prompt" in c and c["prompt"] != man["messages"]):
                c.pop("prompt", None)
                return {}
            c["prompt"] = man["messages"]
        return man if man.get("messages") == c.get("prompt") else {}

    def rawfile(self, k):
        if k in self.raw:
            return self.raw[k]
        if k in self.live:
            return self.live[k]
        path, offset = self.where[k]
        if offset is None:
            return get(path, {})
        if path.is_symlink() or not path.resolve().is_relative_to(self.dir):
            raise ValueError("Invalid record path")
        with open(path, "rb") as f:
            f.seek(offset)
            c = json.loads(f.readline())
            if c.get("input_sha256") or isinstance(c.get("prompt"), str):
                self.restore(self.dir, c)
            return c

    def indata(self, k):
        if k in self.detail:
            return self.detail[k]
        if k in self.inputs:
            return self.inputs[k]
        c = self.rawfile(k)
        if k.startswith("m"):
            return blocks(c["prompt"])
        return [block("输入", c["inputs"])] if c.get("inputs") is not None else []

    def strings(self, k):
        return [a["text"] for a in self.indata(k)]

    def msg(self, k):
        return [m.get("content") if isinstance(m.get("content"), str) else "" for m in self.rawfile(k)["prompt"]]

    def sources(self, k, msgs, m):
        d = defaultdict(list)
        texts = [x.get("content", "") if isinstance(x.get("content"), str) else "" for x in msgs]
        art = []
        if m.get("messages") == msgs:
            self.loaded.add(k)
            # The packed material is inserted after leading system/developer messages.
            # Use only the actual message, never recreate it from a pile of candidates.
            pos = next(
                (n for n, msg in enumerate(msgs) if msg.get("role") not in ("system", "developer")),
                None,
            )
            kept = [
                e for e in m.get("entries", []) if e.get("id") != "current_call" and e.get("precision") != "dropped"
            ]
            if (
                pos is not None
                and kept
                and texts[pos].startswith("[")
                and all(isinstance(e.get("content"), str) and e["content"] and e["content"] in texts[pos] for e in kept)
            ):
                self.packed[k] = pos
            policy = m.get("policy") or {}
            library = m.get("memory_library") or {}
            fmt = library.get("format")
            if not fmt and library.get("configured") and library.get("pack"):
                fmt = "export"
            # Keep accounting separate from both the messages and today's default policy.
            draft = m.get("draft") if isinstance(m.get("draft"), dict) else {}
            cache = draft.get("cache") if isinstance(draft.get("cache"), dict) else {}
            changes = draft.get("changes") if isinstance(draft.get("changes"), list) else []
            self.loading[k] = {
                **({"draft": {
                    "version": draft["version"],
                    "tokens": draft.get("tokens"),
                    "budget": draft.get("budget"),
                    "hits": cache.get("hits"),
                    "misses": cache.get("misses"),
                    "compressed": sum(
                        1 for row in changes if isinstance(row, dict)
                        and isinstance(row.get("chars_after"), int) and isinstance(row.get("chars_before"), int)
                        and row["chars_after"] < row["chars_before"]
                    ),
                }} if draft.get("version") else {}),
                "version": policy.get("version"),
                "format": fmt,
                "limit": policy.get("limit"),
                "supplement": policy.get("supplement_tokens", m.get("supplement_tokens")),
                "budget": draft.get("budget", m.get("budget")),
                "used": draft.get("tokens", m.get("tokens")),
                "reserved": m.get("reserved_tokens"),
                "excluded": len(m["dropped"]) if "dropped" in m else None,
                "precision": Counter(e.get("precision") or "unknown" for e in kept),
                "sources": Counter(
                    entry_source(e)
                    for e in kept
                    if entry_source(e)
                    and isinstance(e.get("content"), str)
                    and e["content"]
                    and any(e["content"] in v for v in texts)
                ),
                "packet": self.packed.get(k),
            }
        for e in m.get("entries") or []:
            src = entry_source(e)
            s = e.get("content")
            if not src or not s or not isinstance(s, str) or e.get("precision") == "dropped":
                continue
            if not any(s in v for v in texts):
                continue
            if self.items[k]["node"] == "coder":
                d[src].append(None)
                continue
            d[src].append((e["id"], s))
            if src in ("artifacts", "literature", "contract"):
                art.append((e["id"], s))
        if self.items[k]["node"] == "coder":
            for v in msgs:
                if v.get("role") in ("system", "developer"):
                    d["ctool"].append(None)
            if any("## This iteration's task" in v for v in texts):
                d["artifacts"].append(None)
        else:
            self.inputs[k] = blocks(msgs)
            self.art[k] = art
            first_task = next(
                (
                    j
                    for j, msg in enumerate(msgs)
                    if j != self.packed.get(k) and msg.get("role") in ("user", "system", "developer")
                ),
                None,
            )
            for i, s in enumerate(texts):
                if i == self.packed.get(k):
                    continue
                if "JSON" in s[:110] and ("只输出" in s[:110] or "JSON Schema" in s[:110]):
                    d["schema"].append(("输出格式", s))
                    continue
                if i == first_task and k in self.packed and s and not s.startswith(("[contract", "[记忆库")):
                    d["kernel"].append(("已填入的角色消息", s))
                for src, heads in HEADS.items():
                    for title in heads:
                        if "# " + title not in s:
                            continue
                        v = section(s, title)
                        if v and not v.startswith("见上下文条目") and len(v) > 3:
                            d[src].append((title, v))
        for src, data in d.items():
            if data:
                self.sourceids[src].append(k)
                if any(data):
                    self.fragments[k][src] = data

    def source_data(self, k, src):
        if k in self.fragments and src in self.fragments[k]:
            return self.fragments[k][src]
        c = self.rawfile(k)
        man = self.restore(self.dir, c)
        items = []
        msgs = self.msg(k)
        for e in man.get("entries", []):
            s = e.get("content")
            if entry_source(e) == src and s and e.get("precision") != "dropped" and any(s in v for v in msgs):
                items.append((e["id"], s))
        if src == "ctool":
            items.extend(
                (m["role"], m["content"])
                for m in c["prompt"]
                if m.get("role") in ("system", "developer") and isinstance(m.get("content"), str)
            )
        if src == "artifacts":
            for s in msgs:
                z = section(s, "This iteration's task")
                if z:
                    items.append(("本轮任务", z))
        return items

    def extra(self):
        for name, a in self.approvals.items():
            node = (
                "start"
                if name == "contract"
                else "approval"
                if name.startswith("ranking:")
                else "finish"
                if name.startswith("conclusion:")
                else "evaluate"
                if name.startswith("target-")
                else None
            )
            if not node:
                continue
            k = "g" + str(len(self.real))
            self.register(
                k,
                node,
                (
                    "研究约定"
                    if node == "start"
                    else "路线选择"
                    if node == "approval"
                    else "确认结论"
                    if node == "finish"
                    else "目标确认"
                )
                + " · "
                + str(len(self.by[node]) + 1),
                a.get("created") or a.get("answered"),
            )
            self.real[k] = a
            p = a.get("payload") or {}
            self.detail[k] = [block("收到的内容", p)]
            self.meta[k] = dict(ts=a.get("created") or a.get("answered") or 0)
            if node == "start" and not self.discussion:
                self.discussion = (p.get("contract") or {}).get("discussion_id")
        disc = self.discussion
        if self.archived or not disc or not re.fullmatch("discussion-[0-9a-f-]+", disc):
            return
        folder = self.root / "discussions" / disc
        ff = folder / "llm_calls.jsonl"
        if (
            not ff.is_file()
            or ff.is_symlink()
            or folder.is_symlink()
            or folder.parent.is_symlink()
            or not folder.resolve().is_relative_to(self.root)
        ):
            return
        for i, line in enumerate(lines(ff)):
            d = decode(line)
            if not d:
                continue
            man = self.restore(folder, d)
            if not d.get("prompt"):
                continue
            x = "d" + str(i)
            self.register(x, "discuss", "讨论纪要 · " + str(len(self.by["discuss"]) + 1), d["ts"])
            self.detail[x] = blocks(d["prompt"])
            self.meta[x] = d
            self.live[x] = d
            self.sources(x, d["prompt"], man)

    def imported_handoff(self, markers):
        # A file alone can be an unconsumed proposal. Require an import event for exactly this set.
        if not self.handoff or not all(isinstance(v, dict) and v.get("imported") is True for v in self.handoff):
            return
        ids = [v.get("id") for v in self.handoff]
        for event in markers:
            if event.get("imported") != ids:
                continue
            self.register("import", "approval", "已导入交接包", event["ts"])
            self.real["import"] = {"payload": event}
            self.detail["import"] = [block("导入的交接包", self.handoff)]
            self.meta["import"] = {"ts": event["ts"]}
            break

    def director(self):
        # A project-wide director log can serve many studies. Accept only a request
        # whose own context explicitly identifies this study or its linked discussion.
        folder = self.root / "director"
        ff = folder / "llm_calls.jsonl"
        if not ff.is_file() or ff.is_symlink() or folder.is_symlink():
            return
        for i, line in enumerate(lines(ff)):
            c = decode(line)
            if not c or not c.get("tag", "").startswith("director."):
                continue
            man = self.restore(folder, c)
            msgs = c.get("prompt") or []
            payload = None
            for m in msgs:
                text = m.get("content")
                if not isinstance(text, str):
                    continue
                at = text.rfind('\n{"input":')
                if at < 0:
                    continue
                value, raw = val(text[at + 1 :])
                if not isinstance(value, dict) or text[at + 1 + len(raw) :].strip():
                    continue
                ctx = value.get("context") or {}
                if not isinstance(ctx, dict):
                    continue
                if ctx.get("object") != self.dir.name and not (
                    self.discussion and ctx.get("discussion") == self.discussion
                ):
                    continue
                if ctx.get("discussion") and self.discussion and ctx["discussion"] != self.discussion:
                    continue
                payload = value
                break
            if payload is None:
                continue
            node = "discuss" if ctx.get("discussion") or ctx.get("discussion_only") else "director"
            key = "dAsk" + str(i)
            self.register(key, node, "主控对话 · " + str(len(self.by[node]) + 1), c.get("ts"))
            self.detail[key] = blocks(msgs)
            self.meta[key] = c
            self.live[key] = c
            self.sources(key, msgs, man)
        self.by["discuss"].sort(key=lambda k: self.meta[k].get("ts") or 0)
        for k in self.by["discuss"]:
            c = self.meta[k]
            response = decode(c.get("output")) or {}
            if not isinstance(response, dict):
                continue
            text = (response.get("args") or {}).get("text") if isinstance(response.get("args"), dict) else None
            if not isinstance(text, str) or len(text) < 8:
                continue
            for b in self.by["discuss"]:
                if self.meta[b]["ts"] <= c["ts"]:
                    continue
                if any(text in s for s in self.strings(b)):
                    self.link(k, b, "后续讨论收到的回复", text)
                    break

    def live_calls(self, live):
        for row, record, node in live:
            msgs = record.get("messages")
            if not msgs or not node:
                continue
            key = "l" + str(row["id"])
            self.register(key, node, "请求已发送", row.get("started"), act=row.get("activity_id"))
            self.meta[key] = dict(ts=row.get("started") or 0, tag=row.get("tag") or "")
            self.live[key] = {"prompt": msgs}
            self.detail[key] = blocks(msgs)
            self.sources(key, msgs, record)

    def link(self, a, b, label, raw, guard=None):
        if not raw or not a or not b or a == b:
            return
        if isinstance(raw, str):
            raw = [(label, raw)]
        if not raw:
            return
        if guard is None:
            guard = self.strings(b)
        for _, s in raw:
            if not isinstance(s, str) or not s or not any(s in text for text in guard):
                raise ValueError("Downstream evidence missing %s > %s %s" % (a, b, label))
        obj = {"dst": b, "title": label, "blocks": [block(n, s) for n, s in raw]}
        if obj not in self.links[a]:
            self.links[a].append(obj)

    def field(self, a, b, label, key, value):
        if value is None or value in ("", [], {}):
            return
        # Program inputs are structured objects. Keep their original field values as recorded.
        if b in self.real:
            p = self.real[b]["payload"]
        else:
            p = self.rawfile(b).get("inputs") or {}
        if not isinstance(p, dict) or p.get(key) != value:
            raise ValueError("Unknown receiver field")
        obj = {"dst": b, "title": label, "blocks": [block(label, value)], "field": key}
        if obj not in self.links[a]:
            self.links[a].append(obj)

    def later(self, k, nodes):
        return [b for b in self.calls if self.items[b]["node"] in nodes and self.meta[b]["ts"] > self.meta[k]["ts"]]

    def tag(self, k):
        return self.meta[k].get("tag", "")

    def output(self, k):
        return self.rawfile(k).get("output", "")

    def handoffs(self):
        # A link must be supported by the receiver's own messages, payload or tool request.
        natural = [k for k in self.calls if self.items[k]["node"] != "coder"]
        self.rq = []
        for k in self.by["discuss"]:
            result = decode(self.meta[k].get("output", "")) or {}
            for b in self.by["start"]:
                task = self.real[b]["payload"]["contract"]
                if isinstance(result, dict):
                    goals = result.get("goals_constraints") or []
                    shared = [
                        v
                        for v in goals
                        if isinstance(v, str)
                        and len(v) > 8
                        and any(v in str(task.get(z)) for z in ("objective", "constraints"))
                    ]
                    if shared:
                        for attr in ("objective", "constraints"):
                            if task.get(attr) and any(v in str(task[attr]) for v in shared):
                                self.subvalue(
                                    k,
                                    b,
                                    "确认的研究目标",
                                    ["contract", attr],
                                    self.real[b]["payload"],
                                    attr,
                                )
        for k in self.by["start"]:
            con = self.real[k]["payload"].get("contract", {})
            for b in self.by["analyze"] + self.by["refine"]:
                for eid, s in self.art.get(b, []):
                    part = decode(s)
                    if (
                        eid == "contract"
                        and isinstance(part, dict)
                        and part.get("objective") == con.get("objective")
                        and part.get("objective")
                    ):
                        self.link(k, b, "研究约定", s)
        for k in natural:
            tag = self.tag(k)
            out = self.output(k)
            o = decode(out) or {}
            if not isinstance(o, dict):
                o = {}
            node = self.items[k]["node"]
            for b in natural:
                if self.meta[b]["ts"] <= self.meta[k]["ts"]:
                    continue
                after = self.tag(b)
                texts = self.msg(b)
                if after.split(":")[0] == tag.split(":")[0] and ":repair" in after:
                    if out and len(out) > 10 and any(out == v for v in texts):
                        self.link(k, b, "修复输入", out)
                        break
                if (
                    tag.split(":")[0].endswith(".draft")
                    and after.startswith(tag.split(".draft")[0] + ".")
                    and isinstance(o.get("plan"), str)
                ):
                    plan = o["plan"]
                    if plan and any(plan in v for v in texts):
                        self.link(k, b, "草稿", plan)
                if tag.split(":")[0].endswith(".part1") and after.startswith(tag.split(".part1")[0] + ".part2"):
                    for s in texts:
                        if not s or not o:
                            continue
                        part = decode(s)
                        if (
                            isinstance(part, dict)
                            and len(part) > 1
                            and eqkey(part, o)
                            and (part.get("id") or len(s) > 80)
                        ):
                            if (
                                self.meta[k]["family"] == self.meta[b]["family"]
                                and self.meta[k]["iteration"] == self.meta[b]["iteration"]
                            ):
                                self.link(k, b, "分段 1", s)
                            break
            retry = any(x["title"] == "修复输入" for x in self.links[k])
            if retry:
                continue
            if (
                node == "analyze"
                and self.a
                and (
                    o.get("research_questions") == self.a.get("research_questions")
                    or o.get("baseline_understanding") == self.a.get("baseline_understanding")
                )
            ):
                self.analysis(k)
            if node == "research":
                self.research(k, o)
            if node == "propose" and "draft" not in tag and "part1" not in tag:
                for pid, p in self.props.items():
                    if not o:
                        continue
                    if (o.get("id") == pid and p.get("title") == o.get("title")) or (
                        o.get("implementation_spec") and p.get("implementation_spec") == o["implementation_spec"]
                    ):
                        self.pids[k] = pid
                        for b in self.later(k, {"critique", "revise"}):
                            for eid, s in self.art[b]:
                                if eid.startswith("artifact:") and decode(s) == p:
                                    self.link(k, b, pid + " 提案", s)
            if node == "critique" and o.get("proposal_id"):
                pid = o["proposal_id"]
                self.pids[k] = pid
                role = "peer" if ".peer" in tag else "reviewer"
                for b in self.later(k, {"revise"}):
                    if ":repair" in self.tag(b):
                        continue
                    for eid, s in self.art[b]:
                        if not eid.startswith("artifact:"):
                            continue
                        for item, raw in parts(s):
                            if eqkey(o, item) and item.get("role") == role:
                                self.link(k, b, pid + " 质询", raw)
            if node == "revise":
                for pid, v in self.revised.items():
                    p = v.get("proposal", {})
                    q = o.get("proposal", {})
                    valid = bool(o.get("rebuttals")) and o.get("rebuttals") == v.get("rebuttals")
                    if not (valid or (q and q == p) or p == o):
                        continue
                    if not any(
                        decode(s) == self.props.get(pid) for eid, s in self.art[k] if eid.startswith("artifact:")
                    ) and not (q and q == p or o == p):
                        continue
                    self.pids[k] = pid
                    for b in self.later(k, {"judge", "critique"}):
                        for eid, s in self.art[b]:
                            if not eid.startswith(("predict:", "judge:", "artifact:")):
                                continue
                            entry = decode(s)
                            if entry == p:
                                self.link(k, b, pid + " 修订稿", s)
                            elif isinstance(entry, dict) and entry.get("proposal") == p:
                                m = re.search(r'"proposal"\s*:\s*', s)
                                if m:
                                    obj, raw = val(s[m.end() :])
                                    if obj == p:
                                        self.link(k, b, pid + " 修订稿", raw)
            if node == "judge":
                side = tag.split(":")[0].split(".")[-1]
                recorded = self.judgements.get(side, {})
                if ".judge." in tag and o.get("scores") and recorded:
                    saved = recorded.get("scores", []) if isinstance(recorded, dict) else []
                    if any(eqkey(v, z) for v in o["scores"] if isinstance(v, dict) for z in saved):
                        for b in self.by["approval"]:
                            a = self.real[b]
                            v = a.get("payload", {})
                            ranking = v.get("ranking")
                            if (
                                ranking
                                and self.meta[k]["call_id"] in v.get("call_ids", [])
                                and any(p.get("title") and p["title"] in str(ranking) for p in self.ranking)
                            ):
                                self.field(k, b, "合并后的审批排序", "ranking", ranking)
        self.code_transfers()

    def analysis(self, k):
        for b in self.later(k, {"propose", "research"}):
            text = self.msg(b)
            if len(text) < 2:
                continue
            s = text[1]
            if self.tag(b).startswith("step1.screen"):
                v, raw = val(section(s, "调研问题"))
                if v and isinstance(v, list) and all(a in self.a.get("research_questions", []) for a in v):
                    self.link(k, b, "调研问题", raw)
                    self.rq.append(k)
            if self.items[b]["node"] == "propose":
                v, raw = val(section(s, "问题分析"))
                dest = []
                if v and eqkey(v, self.a):
                    dest.append(("问题分析", raw))
                if m := re.search(r"负责方向「\s*", s):
                    d, frag = val(s[m.end() :])
                    if d and d in self.a.get("directions", []):
                        dest.append(("分配方向", frag))
                if dest:
                    self.link(k, b, "问题分析与方向", dest)
        queries = {
            v for r in self.a.get("research_questions", []) for v in r.get("paper_queries", []) if isinstance(v, str)
        }
        for b in self.by["rtools"]:
            if self.tag(b) != "step1.sources":
                continue
            q = (self.raw[b].get("inputs") or {}).get("query")
            if q and q in queries:
                self.field(k, b, "实际检索词", "query", q)

    def research(self, k, o):
        if self.tag(k).startswith("step1.screen"):
            selected = {v.get("id") or v.get("source_id") if isinstance(v, dict) else v for v in o.get("selected", [])}
            for b in self.by["rtools"]:
                if self.tag(b) != "step1.fetch" or self.meta[b]["ts"] <= self.meta[k]["ts"]:
                    continue
                s = (self.raw[b].get("inputs") or {}).get("source")
                if isinstance(s, dict) and s.get("id") in selected:
                    if any(s.get("title") and s["title"] in t for t in self.msg(k)):
                        self.field(k, b, "已送入抓取的来源", "source", s)
        if self.tag(k).startswith("step1.card"):
            for b in self.later(k, {"propose", "critique", "revise", "judge", "analyze"}):
                for eid, s in self.art[b]:
                    if not eid.startswith("literature:"):
                        continue
                    v = decode(s)
                    if not isinstance(v, dict):
                        continue
                    if o.get("mechanism") and v.get("mechanism") == o["mechanism"] and v.get("quote") == o.get("quote"):
                        self.link(k, b, "入选证据卡", s)

    def code_transfers(self):
        previous = {}
        attempts = set()
        tools = set()
        tasks = {}
        for k in self.by["coder"]:
            c = self.rawfile(k)
            msgs = c["prompt"]
            family = c.get("family")
            iteration = c.get("iteration")
            grp = (family, iteration)
            if not family or not iteration:
                continue
            prev = previous.get(grp)
            previous[grp] = (k, c.get("output") or "")
            # A tool call ID is a join key. Replayed history is never counted as a new action.
            for j, m in enumerate(msgs):
                role = m.get("role")
                if role != "assistant":
                    continue
                for tc in m.get("tool_calls") or []:
                    tid = tc.get("id")
                    if not tid or tid in tools:
                        continue
                    tools.add(tid)
                    act = self.toolevents.get(tid)
                    if not act:
                        continue
                    orig = self.rawfile(act)
                    args = (tc.get("function") or {}).get("arguments")
                    if isinstance(args, str):
                        args = decode(args)
                    if (orig.get("family"), orig.get("iteration")) != grp:
                        continue
                    response = next(
                        (q for q in msgs[j + 1 :] if q.get("role") == "tool" and q.get("tool_call_id") == tid),
                        None,
                    )
                    if response is not None:
                        self.link(act, k, "工具返回", dump(response), [dump(response)])
                    if (
                        prev
                        and isinstance(args, dict)
                        and args == orig.get("inputs")
                        and prev[1] == (m.get("content") or "")
                    ):
                        old = self.meta[prev[0]]["ts"]
                        now = self.meta[k]["ts"]
                        if old - 0.5 <= self.meta[act]["ts"] <= now + 0.5:
                            self.link(prev[0], act, "工具参数", dump(orig["inputs"]))
            if grp in attempts:
                continue
            for msg in msgs:
                if not isinstance(msg.get("content"), str):
                    continue
                task, frag = received_task(msg["content"])
                if not task or not re.fullmatch(r"[A-Z][A-Za-z0-9_-]{0,63}", family) or not str(iteration).isdigit():
                    continue
                saved = get(
                    self.dir / "step2" / family / ("i" + str(iteration)) / "task.json",
                    {},
                )
                if (
                    not isinstance(task, dict)
                    or not task.get("implementation_spec")
                    or task.get("implementation_spec") != saved.get("implementation_spec")
                ):
                    continue
                if not eqkey({k: v for k, v in task.items() if k != "researcher_notes"}, saved):
                    continue
                attempts.add(grp)
                tasks[grp] = (task, frag, k)
                if iteration == 1:
                    for a in self.by["approval"]:
                        if a != "import" and family not in (self.real[a].get("answer") or {}).get("selected", []):
                            continue
                        if any(
                            v.get("id") == family
                            and v.get("proposal", {}).get("implementation_spec")
                            and saved.get("implementation_spec") == v["proposal"]["implementation_spec"]
                            for v in self.handoff
                        ):
                            self.link(a, k, family + " 编码任务", frag, [msg["content"]])
                else:
                    prior = self.decisions.get((family, iteration - 1))
                    feedback = task.get("training_feedback")
                    if prior and isinstance(feedback, dict):
                        prior_key, rec, inp = prior
                        if (
                            rec["decision"].get("verdict") == "continue"
                            and feedback.get("parent_commit")
                            and feedback.get("parent_commit") == rec.get("commit")
                            and feedback.get("attempts") == inp["training"].get("attempts")
                        ):
                            marker = re.search(r'"training_feedback"\s*:\s*', frag)
                            if marker:
                                obj, raw = val(frag[marker.end() :])
                                if obj == feedback:
                                    self.link(
                                        prior_key,
                                        k,
                                        "下一轮训练反馈",
                                        raw,
                                        [msg["content"]],
                                    )
                    for a in self.by["change"]:
                        meta = self.meta[a]
                        if (meta.get("family"), meta.get("iteration")) != grp or meta["ts"] > c["ts"]:
                            continue
                        o = decode(self.output(a))
                        if not isinstance(o, dict) or any(link["title"] == "修复输入" for link in self.links[a]):
                            continue
                        if o.get("implementation_spec") and o["implementation_spec"] == task.get("implementation_spec"):
                            # Researcher notes are an additional input, not part of this producer's output.
                            if "researcher_notes" in task:
                                useful = []
                                for attr in task:
                                    if attr not in saved or attr == "researcher_notes":
                                        continue
                                    marker = re.search(r'(?m)^ "' + re.escape(attr) + r'"\s*:\s*', frag)
                                    if not marker:
                                        continue
                                    obj, raw = val(frag[marker.end() :])
                                    if obj == task[attr] and raw:
                                        useful.append((attr, raw))
                                if useful:
                                    self.link(
                                        a,
                                        k,
                                        family + " 本轮改动",
                                        useful,
                                        [msg["content"]],
                                    )
                            else:
                                self.link(a, k, family + " 本轮改动", frag, [msg["content"]])
        for k in self.by["finish"]:
            a = self.real[k]
            ans = a.get("answer") or {}
            if ans.get("decision") != "return":
                continue
            comment = ans.get("comment")
            if not comment:
                continue
            for b in self.by["change"]:
                if self.meta[b]["ts"] <= self.meta[k]["ts"]:
                    continue
                for s in self.msg(b):
                    if comment in s:
                        self.link(k, b, "退回意见", comment)
                        break

    def branch(self):
        # Each decision must be present in the archived record and its actual
        # measurement must match the saved pre-decision snapshot.
        self.decisions = {}
        for path in sorted(self.dir.glob("step2/P*/i*/record.json")):
            fam = path.parent.parent.name
            tag = path.parent.name
            if (
                not re.fullmatch(r"P\d+", fam)
                or not re.fullmatch(r"i\d+", tag)
                or not path.resolve().is_relative_to(self.dir)
            ):
                continue
            i = int(tag[1:])
            rec = get(path, {})
            if rec.get("iteration") != i or not rec.get("finalized"):
                continue
            d = rec.get("decision") or {}
            e = rec.get("evidence") or {}
            if not d.get("programmatic") or not d.get("verdict"):
                continue
            m = get(path.parent / "measurement.json", {})
            tr = e.get("training", {})
            if not m or not tr.get("steps") or "screen_passed" not in m:
                continue
            if not eqkey(m.get("training"), tr) or any(e.get(k) != v for k, v in m.items() if k != "training"):
                continue
            if d["verdict"] != ("stop" if m["screen_passed"] else "continue"):
                continue
            if rec.get("branch") != "cand/" + self.dir.name + "-" + fam + "-" + tag:
                continue
            key = "v" + fam + "-" + tag
            self.register(key, "decide", fam + " · 轮 " + str(i) + " · 程序", None)
            self.meta[key] = dict(ts=0, family=fam, iteration=i)
            # Only values in the measured input, including the recorded early-acceptance field.
            # Keep derived post-decision plots/verify and the decision itself out of the input.
            inp = {
                k: e[k]
                for k in (
                    "screen_passed",
                    "training",
                    "screen",
                    "performance_targets",
                    "stopped_at",
                    "training_baseline",
                    "checks",
                    "check_gates",
                )
                if k in m
            }
            self.detail[key] = [block("评测输入", inp)]
            self.decisions[fam, i] = (key, rec, inp)
            for b in self.by["finish"]:
                payload = self.real[b].get("payload", {})
                for where in ("frontier", "closest"):
                    entries = payload.get(where)
                    if not isinstance(entries, list):
                        continue
                    for n, ent in enumerate(entries):
                        if not isinstance(ent, dict) or ent.get("id") != rec["branch"][5:]:
                            continue
                        detail = ent.get("details") or {}
                        if detail.get("record") != path.relative_to(self.dir).as_posix() or detail.get(
                            "decision"
                        ) != d.get("verdict"):
                            continue
                        if not ent.get("commit_hash") or ent["commit_hash"] != rec.get("commit"):
                            continue
                        self.subvalue(
                            key,
                            b,
                            "程序决策",
                            [where, n, "details", "decision"],
                            payload,
                            fam + " · 轮 " + str(i) + " · decision",
                        )
        # Inputs recorded by checks and training, correlated by family, iteration, dataset and steps.
        for a in self.by["checks"] + self.by["evaluate"]:
            ac = self.raw.get(a)
            if not ac:
                continue
            found = self.decisions.get((ac.get("family"), ac.get("iteration")))
            if not found:
                continue
            b, rec, p = found
            args = ac.get("inputs", {})
            o = ac.get("output") or {}
            v = (decode(o.get("stdout", "")) or metric_object(o.get("stdout", ""))) if isinstance(o, dict) else {}
            if not isinstance(v, dict) or not v or not isinstance(args, dict):
                continue
            if self.tag(a) == "step2.checks":
                what = args.get("check")
                if what and v == p.get("checks", {}).get(what):
                    self.subvalue(a, b, "随评测提交的检查结果", ["checks", what], p, what)
                continue
            if not self.tag(a).startswith("step2.") or args.get("baseline") or not v.get("metrics"):
                continue
            ds = args.get("dataset")
            for j, trial in enumerate(p["training"].get("attempts", [])):
                if trial.get("steps") != args.get("steps") or not trial.get("steps"):
                    continue
                dsrec = trial.get("datasets", {}).get(ds) or {}
                if dsrec.get("metrics") == v["metrics"]:
                    self.subvalue(
                        a,
                        b,
                        "送入决策的读数",
                        ["training", "attempts", j, "datasets", ds, "metrics"],
                        p,
                        ds + " · metrics",
                    )
        for a, m in self.real.items():
            p = m.get("payload", {})
            cand = p.get("candidate")
            if not cand or not isinstance(cand, str) or (m.get("answer") or {}).get("approve") is not True:
                continue
            for _, (key, r, inp) in self.decisions.items():
                if r.get("branch") != cand and r.get("branch") != "cand/" + cand:
                    continue
                if p.get("steps") and inp["training"].get("accepted_at") == p.get("steps"):
                    self.subvalue(
                        a,
                        key,
                        "已确认的训练步数",
                        ["training", "accepted_at"],
                        inp,
                        "accepted_at",
                    )

    def subvalue(self, k, b, title, path, obj, label):
        z = obj
        for name in path:
            z = z[name]
        assert z is not None
        if b in self.real:
            assert obj == self.real[b]["payload"]
        else:
            assert dump(obj) == self.indata(b)[0]["text"]

        # Also give the inspector the exact location in the pretty-printed receiving field.
        def loc(container, steps, level=0):
            name = steps[0]
            pattern = json.dumps(name, ensure_ascii=False) + ": " if isinstance(name, str) else ""
            members = list(container.items()) if isinstance(container, dict) else list(enumerate(container))
            offset = 2
            for key, value in members:
                pre = json.dumps(key, ensure_ascii=False) + ": " if isinstance(key, str) else ""
                field = json.dumps(value, ensure_ascii=False, indent=2).replace("\n", "\n" + "  " * (level + 1))
                start = offset + 2 * (level + 1)
                if key == name:
                    if len(steps) == 1:
                        return start + len(pattern), len(field)
                    j, L = loc(value, steps[1:], level + 1)
                    return start + len(pattern) + j, L
                offset = start + len(pre) + len(field) + 2

        offset, length = loc(obj, path)
        assert decode(dump(obj)[offset : offset + length]) == z
        # Strings are displayed as the actual value, just like other structured field values.
        link = {
            "dst": b,
            "title": title,
            "blocks": [block(label, z)],
            "path": path,
            "span": [offset, length],
        }
        if link not in self.links[k]:
            self.links[k].append(link)

    def program(self):
        gates = (
            [decode(line) for line in lines(self.dir / "gates.jsonl")] if (self.dir / "gates.jsonl").exists() else []
        )
        for k in self.by["judge"]:
            if ".judge." not in self.tag(k):
                continue
            if not any(
                g
                and g.get("check") == "judgement"
                and g.get("accepted") is not False
                and self.meta[k]["call_id"] in g.get("call_ids", [])
                and "step1/r0/ranking.json" in g.get("artifacts", [])
                for g in gates
            ):
                continue
            for b in self.by["approval"]:
                content = self.real[b].get("payload", {}).get("ranking", "")
                if (
                    content
                    and self.ranking
                    and all(r.get("title") and r["title"] in str(content) for r in self.ranking)
                ):
                    self.field(k, b, "合并后的审批排序", "ranking", content)
        for k in self.by["rtools"]:
            act = self.raw[k]
            out = act.get("output")
            args = act.get("inputs") or {}
            if not out:
                continue
            for b in self.by["research"]:
                if self.meta[k]["ts"] > self.meta[b]["ts"]:
                    continue
                if self.tag(k) == "step1.sources" and self.tag(b).startswith("step1.screen") and isinstance(out, list):
                    loaded = []
                    for eid, s in self.art[b]:
                        if not eid.startswith("source:"):
                            continue
                        v = decode(s)
                        if not v or args.get("query") != v.get("query"):
                            continue
                        if any(
                            r.get("title") and r["title"] == v.get("title") and r.get("url") == v.get("url")
                            for r in out
                            if isinstance(r, dict)
                        ):
                            loaded.append((eid, s))
                    if loaded:
                        self.link(k, b, "筛选收到的来源", loaded)
                if self.tag(k) == "step1.fetch" and self.tag(b).startswith("step1.card") and isinstance(out, dict):
                    text = out.get("text") or ""
                    rs = [
                        (eid, s) for eid, s in self.art[b] if eid.startswith("reading:") and len(s) > 60 and s in text
                    ]
                    if rs:
                        self.link(k, b, "制卡收到的原文片段", rs)
        for k in self.by["evaluate"]:
            if k not in self.raw:
                continue
            a = self.raw[k]
            args = a.get("inputs", {})
            out = a.get("output", {})
            if not isinstance(out, dict) or not isinstance(args, dict) or self.tag(k) == "evaluation.queue":
                continue
            data = metric_object(out.get("stdout", ""))
            if not isinstance(data, dict) or not data.get("metrics"):
                continue
            for b, r in self.real.items():
                p = r.get("payload", {})
                candidate = p.get("candidate", "")
                if not isinstance(candidate, str) or not candidate.endswith(
                    "-" + str(a.get("family")) + "-i" + str(a.get("iteration"))
                ):
                    continue
                if args.get("steps") != p.get("steps") or args.get("baseline"):
                    continue
                if self.meta[k]["ts"] > self.meta[b]["ts"] and self.meta[b]["ts"]:
                    continue
                matched = [
                    v
                    for v in p.get("readings", [])
                    if v.get("dataset") == args.get("dataset")
                    and v.get("value") is not None
                    and v["value"] == data["metrics"].get(v["metric"])
                ]
                if matched:
                    self.links[k].append(
                        {
                            "title": "目标确认收到的读数",
                            "dst": b,
                            "blocks": [block("读数", v) for v in matched],
                            "field": "readings",
                            "sub": True,
                        }
                    )
        # Link only matching check values visible in a later logged repair request.
        for k in self.by["checks"]:
            a = self.raw[k]
            o = a.get("output", {})
            if not isinstance(o, dict):
                continue
            res = decode(o.get("stdout", ""))
            if not isinstance(res, dict):
                continue
            for b in self.by["coder"]:
                mc = self.meta[b]
                if (
                    mc.get("family") != a.get("family")
                    or mc.get("iteration") != a.get("iteration")
                    or mc["ts"] < self.meta[k]["ts"]
                ):
                    continue
                msgs = self.msg(b)
                matches = [
                    s
                    for s in res.get("problems", [])
                    if isinstance(s, str) and len(s) > 8 and any(s in text for text in msgs)
                ]
                if matches:
                    self.link(
                        k,
                        b,
                        "检查退回",
                        [(a["inputs"].get("check", "检查"), t) for t in matches],
                        msgs,
                    )
                    break

    def menu(self):
        menus = {}
        for node, keys in self.by.items():
            menus["n:" + node] = list(keys)
        for id, keys in self.sourceids.items():
            menus["c:" + id] = list(keys)
        # These four boxes are views of a selected final request. Earlier
        # candidate sets and intermediate rankings are not handoff records.
        assembled = [k for k in self.items if k in self.loaded and self.items[k]["node"] != "ctools"]
        for p in ["render", "rank", "collect", "budget"]:
            menus["p:" + p] = assembled if p == "render" else [k for k in assembled if k in self.packed]
        menus["x:orchestrator"] = [k for k in self.items if k in self.real or k.startswith("v")]
        menus["x:director"] = list(self.by.get("director", [])) + list(self.by.get("discuss", []))
        for pid, node in PRODUCTS.items():
            keys = list(self.by.get(node, []))
            if pid == "minutes":
                keys = [k for k in keys if self.tag(k).startswith("director.minutes")]
            if pid == "cards":
                keys = [k for k in keys if self.tag(k).startswith("step1.card")]
            if pid == "ranking":
                keys = [k for k in keys if ".judge." in self.tag(k)]
            if pid == "proposals":
                keys = [k for k in keys if not any(x in self.tag(k) for x in [".draft", ".part1"])]
            if pid == "revisions":
                keys = [k for k in keys if not any(link["title"] == "修复输入" for link in self.links[k])]
            if pid == "readings":
                keys = [k for k in keys if k.startswith("a") and self.tag(k) != "evaluation.queue"]
            menus["o:" + pid] = keys
        menus["n:rq"] = list(dict.fromkeys(self.rq))
        for k, t in self.items.items():
            t["n"] = len(self.links[k])
            if k in self.pids and self.pids[k] not in t["label"]:
                t["label"] += " · " + self.pids[k]
        return {"items": self.items, "menus": menus, "loading": self.loading}

    def view(self, box, k):
        if k not in self.catalogue["menus"].get(box, []):
            raise ValueError("Unknown node")
        if box.startswith("c:"):
            # These are only the portions present in this particular request.
            sent = [block(n, s) for n, s in self.source_data(k, box[2:])]
            outs = [{"dst": k, "blocks": sent, "title": "已装载的片段"}] if sent else []
            return {
                "input": [],
                "out": outs,
                "source": True,
                "emptyIn": "来源框没有单独的上游输入记录",
            }
        ins = self.indata(k)
        outs = self.links[k]
        if box.startswith("p:"):
            packet = [block("已装载资料", self.msg(k)[self.packed[k]])] if k in self.packed else []
            if box == "p:render":
                return {
                    "input": packet,
                    "out": [{"dst": k, "blocks": ins, "title": "最终请求"}],
                    "emptyIn": "未记录独立的资料包",
                }
            if box == "p:rank":
                return {
                    "input": [],
                    "out": [
                        {
                            "dst": k,
                            "box": "p:render",
                            "blocks": packet,
                            "title": "装载后的资料包",
                        }
                    ]
                    if packet
                    else [],
                    "emptyIn": "没有单独保存排序前的输入",
                }
            # The receipt does not log collect -> budget or budget -> rank payloads.
            # The final packed material is evidence of delivery, not an intermediate handoff.
            return {
                "input": packet,
                "out": [],
                "finalMaterial": True,
                "emptyOut": "未单独记录「按节点选源 → 核算预算」的内容"
                if box == "p:collect"
                else "未单独记录「核算预算 → 排序与摘要」的内容",
            }
        if box == "o:diff":
            # A command passed to a tool does not prove delivery of a diff to a check.
            outs = [v for v in outs if v.get("field") in ("diff", "patch")]
        if box == "o:nextchange":
            outs = [v for v in outs if "本轮改动" in v["title"]]
        if box == "o:analysis":
            outs = [v for v in outs if v["title"] == "问题分析与方向"]
        if box == "o:report":
            outs = [v for v in outs if v["title"] != "退回意见"]
        if box == "n:rq":
            outs = [v for v in outs if v["title"] in ("调研问题", "实际检索词")]
        if box in ("o:cards", "o:proposals", "o:revisions", "o:ranking", "o:critiques"):
            outs = [v for v in outs if v["title"] not in ("修复输入", "草稿", "分段 1")]
        return {"input": ins, "out": outs}
