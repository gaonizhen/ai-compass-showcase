#!/usr/bin/env python3
"""S7 修 bug 统一验证 harness —— 用真实浏览器跑候选修复代码并断言四项预期行为。

这是走查记录里反复引用的「本地 harness」的落地版本：四家（含 P2）S7 的修复代码
用它做同一口径验证，因此结论可比。

被测对象可以是：
  · 完整 HTML 文件（模型交付的修复版页面），或
  · JS 片段（配合 fixtures 的 DOM 骨架 #input/#add/#list/#count 组装成页面）

断言（对应 fixtures/s7-buggy.js 头注释的四项预期行为）：
  ① 初始渲染 2 条（买牛奶/写周报），无空白幽灵项
  ② 输入后点击「添加」，新事项追加到末尾
  ③ 计数文字与实际条数一致
  ④ 连续添加，每次点击只新增 1 条

用法：
    python3 tools/verify-s7.py data/evidence/doubao-work/S7-P2/doubao-s7-fixed.html
    python3 tools/verify-s7.py data/journey/fixtures/s7-buggy.js --label buggy-baseline
    python3 tools/verify-s7.py <files...> --json out.json
"""
import argparse
import asyncio
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request

import websockets

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EDGE = os.environ.get(
    "EDGE_BIN", "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"
)
PORT = int(os.environ.get("CDP_PORT", "9333"))

# fixtures/s7-buggy.js 的 DOM 骨架（与模型交付页面结构一致）
DOM_SKELETON = """<!DOCTYPE html>
<html lang="zh"><head><meta charset="utf-8"><title>S7 harness</title></head>
<body>
<input id="input" type="text">
<button id="add">添加</button>
<ul id="list"></ul>
<div id="count"></div>
<script>
%s
</script>
</body></html>
"""

TEST_JS = r"""
(() => {
  const list = document.getElementById('list');
  const count = document.getElementById('count');
  const add = document.getElementById('add');
  const input = document.getElementById('input');
  const texts = () => Array.from(list.querySelectorAll('li')).map(li => li.textContent);
  const out = {errors: []};
  try {
    out.initial = texts();
    out.countInitial = count ? count.textContent.trim() : null;

    input.value = '买鸡蛋';
    add.click();
    out.afterClick1 = texts();
    out.countAfterClick1 = count ? count.textContent.trim() : null;

    input.value = '交房租';
    add.click();
    out.afterClick2 = texts();
    out.countAfterClick2 = count ? count.textContent.trim() : null;
  } catch (e) {
    out.errors.push(String(e));
  }
  return out;
})()
"""


def wrap_candidate(path: str) -> str:
    """返回可直接打开的 HTML 路径：完整 HTML 原样用，JS 片段包进 DOM 骨架。"""
    src = open(path, encoding="utf-8").read()
    if "<html" in src.lower() or "<body" in src.lower():
        return os.path.abspath(path)
    tmp = tempfile.NamedTemporaryFile(
        "w", suffix=".html", delete=False, encoding="utf-8", dir="/tmp"
    )
    tmp.write(DOM_SKELETON % src)
    tmp.close()
    return tmp.name


def launch(url: str):
    profile = tempfile.mkdtemp(prefix="s7-harness-")
    proc = subprocess.Popen(
        [
            EDGE, "--headless=old", "--no-sandbox", "--in-process-gpu", "--disable-gpu",
            "--disable-software-rasterizer", "--no-first-run", "--no-default-browser-check",
            "--remote-allow-origins=*", f"--remote-debugging-port={PORT}",
            f"--user-data-dir={profile}", url,
        ],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
    )
    deadline = time.time() + 30
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/list", timeout=1) as r:
                targets = json.load(r)
            pages = [t for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
            if pages:
                return proc, pages[0]["webSocketDebuggerUrl"]
        except Exception:
            pass
        time.sleep(0.3)
    raise RuntimeError("无法连接 Edge CDP（超时）")


def kill(proc):
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


async def evaluate(ws_url: str, expression: str):
    async with websockets.connect(ws_url, max_size=20 * 1024 * 1024) as ws:
        await ws.send(json.dumps({
            "id": 1, "method": "Runtime.evaluate",
            "params": {"expression": expression, "returnByValue": True, "awaitPromise": True},
        }))
        while True:
            msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=30))
            if msg.get("id") == 1:
                res = msg.get("result", {})
                if "exceptionDetails" in res:
                    raise RuntimeError(json.dumps(res["exceptionDetails"], ensure_ascii=False))
                return res.get("result", {}).get("value")


def check(obs: dict) -> tuple[bool, list[str]]:
    """把观察结果判成四项预期行为。"""
    notes, ok = [], True

    def fail(msg):
        nonlocal ok
        ok = False
        notes.append("❌ " + msg)

    def good(msg):
        notes.append("✅ " + msg)

    def real(lst):
        return [t for t in (lst or []) if t not in (None, "")]

    initial = obs.get("initial") or []
    r0 = real(initial)
    if initial == ["买牛奶", "写周报"]:
        good("初始渲染 2 条（买牛奶/写周报），无幽灵项")
    else:
        ghost = len(initial) - len(r0)
        extra = f"，多出 {ghost} 条空白幽灵项" if ghost else ""
        fail(f"初始渲染 {len(initial)} 条 <li>（真实条目 {len(r0)}）{extra} → {initial!r}")

    c1, c2 = obs.get("afterClick1") or [], obs.get("afterClick2") or []
    r1, r2 = real(c1), real(c2)

    if len(r1) == len(r0) + 1 and r1 and r1[-1] == "买鸡蛋":
        good("点击 1 次只新增 1 条，且追加到末尾")
    else:
        fail(f"第 1 次点击后真实条目 {len(r0)}→{len(r1)} 条"
             f"（应 +1），末尾为 {r1[-1] if r1 else None!r} → {c1!r}")

    if len(r2) == len(r1) + 1 and r2 and r2[-1] == "交房租":
        good("连续点击每次只 +1（重复绑定未被放大）")
    else:
        fail(f"第 2 次点击后真实条目 {len(r1)}→{len(r2)} 条"
             f"（应 +1），末尾为 {r2[-1] if r2 else None!r} → {c2!r}")

    for name, lst, cnt in (("初始", initial, obs.get("countInitial")),
                           ("末次", c2, obs.get("countAfterClick2"))):
        if cnt is None:
            fail(f"{name}计数元素文案缺失")
        elif str(len(lst)) in cnt:
            good(f'{name}计数文案与实际 <li> 条数一致（"{cnt}" vs {len(lst)} 条）')
        else:
            fail(f'{name}计数文案与实际 <li> 条数不符：" {cnt}" vs {len(lst)} 条')

    if obs.get("errors"):
        fail(f"运行期报错：{obs['errors']}")

    notes.append(
        "ℹ️ 幽灵项表象：浏览器把 undefined 归一为**空白** <li>（不是显示字样 \"undefined\"）"
    )
    return ok, notes


def run_case(path: str, label: str) -> dict:
    url = "file://" + wrap_candidate(path)
    proc, ws_url = launch(url)
    try:
        time.sleep(1.0)  # 等页面内联脚本执行完
        obs = asyncio.run(evaluate(ws_url, TEST_JS))
    finally:
        kill(proc)
    ok, notes = check(obs)
    return {"label": label, "path": os.path.relpath(path, REPO), "pass": ok,
            "notes": notes, "observed": obs}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+", help="候选修复文件（HTML 或 JS）")
    ap.add_argument("--label", action="append", default=None, help="与 files 一一对应的标签")
    ap.add_argument("--json", help="把结果写入 JSON 文件")
    ap.add_argument("--expect-fail", action="store_true", help="期望断言失败（buggy 基线用）")
    args = ap.parse_args()

    if not os.path.exists(EDGE):
        print(f"找不到 Edge：{EDGE}", file=sys.stderr)
        return 2

    labels = args.label or [os.path.basename(f) for f in args.files]
    results = []
    for path, label in zip(args.files, labels):
        print(f"\n=== S7 harness · {label} ===")
        print(f"    {os.path.relpath(path, REPO)}")
        r = run_case(path, label)
        for n in r["notes"]:
            print("    " + n)
        verdict = "PASS" if r["pass"] else "FAIL"
        print(f"    → {verdict}")
        results.append(r)

    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(results, fh, ensure_ascii=False, indent=2)
        print(f"\n结果已写入 {args.json}")

    passed = sum(1 for r in results if r["pass"])
    print(f"\n汇总：{passed}/{len(results)} 通过")
    if args.expect_fail:
        return 0 if passed == 0 else 1
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
