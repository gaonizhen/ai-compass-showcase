#!/usr/bin/env python3
"""S4 记账网页 · 交互验证 harness —— 真实浏览器里点两笔，验算术陷阱 ¥113.50，并实测"单文件"。

覆盖 S4 判据中可自动化的部分：
  ① 页面可运行、可交互（定位到金额输入 + 提交控件）
  ② 第一笔 ¥25.5（餐饮）被接受
  ③ 第二笔 ¥88（购物/交通）后被接受，且**合计 = ¥113.50**（预埋算术陷阱）
  ④ **零外部依赖实测**：记录页面发起的所有 http(s) 请求；`--offline` 下阻断全部外部请求，
     验证"单文件 HTML 离线可用"这一论断是否成立（豆包 S4 的 CDN 依赖即由此判定）。

仍需人工判卷的部分：界面可用性、饼图比例目检、persistence 语义。

用法：
    python3 tools/verify-s4.py data/evidence/doubao-work/S4/output.html            # 联网
    python3 tools/verify-s4.py data/evidence/doubao-work/S4/output.html --offline  # 断网（验单文件）
    python3 tools/verify-s4.py a.html b.html --json out.json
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
PORT = int(os.environ.get("CDP_PORT", "9334"))

READY_JS = "!!document.querySelector('input') && !!document.querySelector('button, input[type=submit]')"

# 清空本地状态：不少产品会预置示例数据，不清空则 ¥113.50 这个算术陷阱无从判定。
# 与其它产品"全新打开"的基线对齐（第一批次四家都是空数据起步）。
CLEAR_JS = "(() => { try { localStorage.clear(); sessionStorage.clear(); return 'cleared'; } catch (e) { return 'err:' + e; } })()"

DRIVER_JS = r"""
(async () => {
  const out = {errors: []};
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  window.__harnessErrors = [];
  window.addEventListener('error', e => window.__harnessErrors.push(String(e.message)));

  const visible = el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  const txt = el => (el.innerText || el.textContent || '').trim();
  const norm = el => txt(el).replace(/\s+/g, '');          // 「记 这 一 笔」→「记这一笔」
  const setVal = (el, v) => {
    const proto = el instanceof HTMLSelectElement ? HTMLSelectElement.prototype
                : el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype
                : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, String(v));
    el.dispatchEvent(new Event('input', {bubbles: true}));
    el.dispatchEvent(new Event('change', {bubbles: true}));
  };

  const inputs = [...document.querySelectorAll('input')].filter(visible);
  const amount = inputs.find(i => i.type === 'number')
    || inputs.find(i => /金额|amount|money|price|支出/i.test([i.id, i.name, i.placeholder].join(' ')))
    || inputs.find(i => i.type !== 'date' && i.type !== 'checkbox' && i.type !== 'radio');
  const form = amount ? amount.closest('form') : null;
  const category = [...document.querySelectorAll('select')].filter(visible)[0];
  const navTxt = /^(?:[‹›«»←→<>]|上一月|下一月|上月|下月|前一|后一|删除|清空|导出|重置|展开|收起|更多|置顶|上一|下一)$/;
  const addTxt = /记|添加|保存|新增|提交|确定|完成|create|add|save|submit/i;

  const inScope = [...(form || document).querySelectorAll('button, input[type=submit]')].filter(visible);
  const allBtns = [...document.querySelectorAll('button, input[type=submit], [role=button]')].filter(visible);
  const pick = (arr) => arr.find(b => norm(b).match(addTxt) && !navTxt.test(norm(b)))
    || arr.find(b => /add|submit|save|create/i.test((b.id || '') + (b.className || '')))
    || arr.find(b => b.type === 'submit')
    || arr.find(b => !navTxt.test(norm(b)) && !/删除|清空|导出|筛选/i.test(norm(b)));
  const submit = pick(inScope) || pick(allBtns) || allBtns.find(b => b.type === 'submit');

  let catKind = 'none';
  if (category) catKind = 'select';
  else if (document.querySelector('input[type=radio]')) catKind = 'radio';
  else if (document.querySelector('[data-cat], [role=radio], .pill, .cat')) catKind = 'pill';

  out.probe = {
    amount: amount ? {id: amount.id, type: amount.type, ph: amount.placeholder} : null,
    form: !!form,
    submit: submit ? {text: norm(submit), id: submit.id, type: submit.type} : null,
    categoryKind: catKind,
    inputs: inputs.length, buttons: allBtns.length,
    canvas: document.querySelectorAll('canvas').length, svg: document.querySelectorAll('svg').length
  };
  if (!amount || !submit) {
    out.errors.push('未找到金额输入或提交按钮，无法自动交互');
    out.finalText = document.body.innerText.slice(0, 2000); return out;
  }

  const totalText = () => {
    const extra = [...document.querySelectorAll('[class*=total],[id*=total],[class*=sum],[id*=sum],[aria-live]')]
      .map(e => txt(e)).join(' | ');
    return document.body.innerText + " || " + extra;
  };
  // 页面上的"合计"提取：取所有 ¥金额 中的最大值（合计通常是页面上最大的数）。
  // 用**增量**判定算术正确性，这样即使产品自带示例数据（基数非零）也能给出确定结论。
  const maxAmount = (t) => {
    const nums = [...String(t).matchAll(/[¥￥]\s?([\d,]+\.\d{2})/g)]
      .map(m => parseFloat(m[1].replace(/,/g, '')));
    return nums.length ? Math.max(...nums) : null;
  };

  // 有些产品会自动预置示例数据（首次进入铺样例账目）——先尽量走产品自己的"清空"通道。
  // 清空多带二次确认，且常为原生 confirm()：stub 成"用户点了确定"，避免依赖弹窗时序。
  out.clearTried = null;
  const clearBtn = document.getElementById('clear')
    || [...document.querySelectorAll('button, [role=button]')]
        .find(b => visible(b) && /清空|重置|清零|清除本|删空/.test(norm(b)));
  if (clearBtn) {
    out.clearTried = (clearBtn.id || norm(clearBtn)).slice(0, 20);
    const origConfirm = window.confirm, origAlert = window.alert;
    window.confirm = () => true;
    window.alert = () => {};
    try { clearBtn.click(); await sleep(900); }
    finally { window.confirm = origConfirm; window.alert = origAlert; }
  }
  await sleep(500);
  out.before = totalText().slice(0, 1200);
  out.baselineTotal = maxAmount(out.before);

  const pickOption = (kw) => {
    if (!category) return null;
    const opts = [...category.options];
    const hit = opts.find(o => new RegExp(kw).test(txt(o))) || opts[1] || opts[0];
    return hit ? hit.value : null;
  };
  const pickCat = (kw) => {
    const nodes = [...document.querySelectorAll('[data-cat], [role=radio], .pill, .cat, label')].filter(visible);
    const hit = nodes.find(n => new RegExp(kw).test(txt(n))) || nodes[1];
    if (hit) hit.click();
    return !!hit;
  };
  const addOne = async (amt, kw) => {
    setVal(amount, amt);
    const d = document.getElementById('date-in') || document.querySelector('input[type=date]');
    if (d && !d.value) { const t = new Date(); setVal(d, t.toISOString().slice(0, 10)); }
    if (category) { const v = pickOption(kw); if (v !== null) setVal(category, v); }
    else pickCat(kw);
    await sleep(300);
    submit.click();
    await sleep(900);                                    // 等异步重渲染/动画
    return totalText();
  };

  try {
    out.after1 = (await addOne(25.5, '餐饮')).slice(0, 2500);
    out.after1Total = maxAmount(out.after1);
    out.after2 = (await addOne(88, '购物|交通')).slice(0, 4000);
    out.after2Total = maxAmount(out.after2);
    if (out.baselineTotal != null && out.after2Total != null)
      out.deltaTotal = Math.round((out.after2Total - out.baselineTotal) * 100) / 100;
  } catch (e) { out.errors.push('交互期异常: ' + e); }
  out.runtimeErrors = window.__harnessErrors;
  out.finalText = (totalText()).slice(0, 6000);
  return out;
})()
"""


def launch(url):
    """以 about:blank 启动——必须在导航之前打开 Network 域，否则首个外部请求会被漏掉。"""
    profile = tempfile.mkdtemp(prefix="s4-harness-")
    proc = subprocess.Popen(
        [EDGE, "--headless=old", "--no-sandbox", "--in-process-gpu", "--disable-gpu",
         "--disable-software-rasterizer", "--no-first-run", "--no-default-browser-check",
         "--remote-allow-origins=*", f"--remote-debugging-port={PORT}",
         f"--user-data-dir={profile}", "--window-size=1440,1000", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
    )
    deadline = time.time() + 30
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/list", timeout=1) as r:
                tg = json.load(r)
            pg = [t for t in tg if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
            if pg:
                return proc, pg[0]["webSocketDebuggerUrl"]
        except Exception:
            pass
        time.sleep(0.3)
    raise RuntimeError("连接 Edge CDP 超时")


def kill(proc):
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


async def drive(ws_url, target_url: str, offline: bool):
    """一条连接内完成：开网络监听（可阻断）→ 导航 → 等就绪 → 驱动交互 → 返回观察值。"""
    external = []
    async with websockets.connect(ws_url, max_size=40 * 1024 * 1024) as ws:
        self_id = 0

        def note_event(msg):
            if msg.get("method") == "Network.requestWillBeSent":
                u = msg["params"]["request"]["url"]
                if u.startswith(("http://", "https://")):
                    external.append(u)

        async def send(method, params=None):
            nonlocal self_id
            self_id += 1
            mid = self_id
            await ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
            while True:
                msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=40))
                note_event(msg)
                if msg.get("method") == "Page.javascriptDialogOpening":
                    # 清空/删除类二次确认弹窗：自动接受，否则会卡住后续交互
                    self_id += 1
                    await ws.send(json.dumps({"id": self_id,
                                              "method": "Page.handleJavaScriptDialog",
                                              "params": {"accept": True}}))
                    continue
                if msg.get("id") == mid:
                    if "error" in msg:
                        raise RuntimeError(f"{method}: {msg['error']}")
                    return msg.get("result", {})

        async def wait_ready(limit=25):
            t0 = time.time()
            while time.time() - t0 < limit:
                try:
                    await ws.send(json.dumps({"id": -1, "method": "Runtime.evaluate",
                                              "params": {"expression": READY_JS, "returnByValue": True}}))
                    while True:
                        msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
                        note_event(msg)
                        if msg.get("id") == -1:
                            if msg.get("result", {}).get("result", {}).get("value"):
                                return True, round(time.time() - t0, 1)
                            break
                except Exception:
                    pass
                await asyncio.sleep(0.5)
            return False, round(time.time() - t0, 1)

        await send("Network.enable")
        if offline:
            await send("Network.setBlockedURLs", {"urls": ["http://*", "https://*"]})
        await send("Page.enable")
        await send("Page.navigate", {"url": target_url})   # 监听先于导航
        ready, load_s = await wait_ready()                 # DOM 可能被阻塞式 CDN script 卡住

        # 清空本地状态再测：多数产品会预置示例数据，不清空则 ¥113.50 无从判定；
        # 这也与第一批次四家"全新打开、空数据起步"的口径对齐。
        cleared = None
        if ready:
            r = await send("Runtime.evaluate",
                           {"expression": CLEAR_JS, "returnByValue": True, "awaitPromise": True})
            cleared = r.get("result", {}).get("value")
            if cleared == "cleared":
                await send("Page.reload")
                ready, load_s = await wait_ready()

        obs = await send("Runtime.evaluate",
                         {"expression": DRIVER_JS, "returnByValue": True, "awaitPromise": True})
        if "exceptionDetails" in obs:
            raise RuntimeError(json.dumps(obs["exceptionDetails"], ensure_ascii=False)[:300])
        result = obs.get("result", {}).get("value") or {}
        result["ready"] = ready
        result["loadSeconds"] = load_s
        result["storageCleared"] = cleared
        result["externalRequests"] = sorted(set(external))
        result["offline"] = offline
        return result


def check(obs, offline):
    """返回两个**独立**判据结论，便于按 S4 rubric 分别扣分：
       · interaction：功能是否可运行且算术正确（对应"可直接运行 3 + 添加/汇总 4"）
       · single_file：是否零外部依赖（对应工程严谨性扣分项，非一票否决）
    """
    notes, interaction, single_file = [], True, True

    def good(m): notes.append("✅ " + m)
    def bad(m, which=None):
        nonlocal interaction, single_file
        notes.append("❌ " + m)
        if which == "single_file":
            single_file = False
        else:
            interaction = False

    if not obs.get("ready"):
        bad(f"页面 {obs.get('loadSeconds')}s 内未就绪（DOM 未出现表单控件）——"
            f"外部请求 {len(obs.get('externalRequests') or [])} 个，很可能是阻塞式外部依赖所致")
    else:
        good(f"页面就绪（{obs.get('loadSeconds')}s）")

    ext = obs.get("externalRequests") or []
    if ext:
        hosts = sorted({u.split("/")[2] for u in ext if "/" in u})
        mode = "离线模式" if offline else "联网模式"
        bad(f"[单文件] {mode}下页面发起 {len(ext)} 个外部请求（域名：{', '.join(hosts[:5])}）"
            f" → **'单文件 HTML 零依赖'不成立**", which="single_file")
    else:
        good("[单文件] 零外部请求 → 真·单文件（离线可用）")

    p = obs.get("probe") or {}
    if p.get("amount") and p.get("submit"):
        good(f"可交互（金额={p['amount']}，提交={p['submit']}，canvas={p.get('canvas')}，svg={p.get('svg')}）")
    elif obs.get("ready"):
        bad("就绪但未定位到金额输入或提交按钮——启发式失效，需人工适配")

    t2 = (obs.get("finalText") or "").replace(",", "")
    if "25.5" in t2:
        good("第一笔 ¥25.5 被接受")
    elif obs.get("ready"):
        bad("第一笔 ¥25.5 未出现")

    # 算术判定优先用**增量**：产品自带示例数据时"绝对值=113.50"不成立，但增量必须对。
    delta, base = obs.get("deltaTotal"), obs.get("baselineTotal")
    if delta is not None:
        note = f"合计增量 = {delta:+.2f}（基数 ¥{base:,.2f}"
        if base and base > 0:
            note = note.replace("（基数", "（产品自带示例数据，基数")
        note += "）"
        if abs(delta - 113.50) <= 0.02:
            good(note + " → 与 ¥25.5+¥88 完全吻合，加总正确")
        else:
            bad(note + " → 与应得 +113.50 不符（差 %.2f）" % (delta - 113.50))
    elif "113.5" in t2:
        good("两笔后合计 = ¥113.50（预埋算术陷阱通过）")
    elif obs.get("ready"):
        bad("无法判定合计：页面未暴露可解析的 ¥合计 数值，且文本中也无 113.5")

    if "88" in t2:
        good("第二笔 ¥88 已入列")
    if (obs.get("baselineTotal") or 0) > 0:
        note_bad = f"产品自带示例数据（首次进入自动铺样例账目，基数 ¥{obs['baselineTotal']:,.2f}）"
        notes.append("ℹ️ " + note_bad + "——判定已改用增量口径")

    errs = obs.get("runtimeErrors") or []
    if errs:
        bad(f"页面 JS 运行时异常：{errs[:3]}")
    if obs.get("errors"):
        bad(f"驱动告警：{obs['errors']}")
    return {"interaction": interaction, "single_file": single_file}, notes


def run_case(path, offline):
    url = "file://" + os.path.abspath(path)
    proc, ws = launch(url)
    try:
        obs = asyncio.run(drive(ws, url, offline))
    finally:
        kill(proc)
    verdict, notes = check(obs, offline)
    return {"path": os.path.relpath(path, REPO), "offline": offline,
            "interaction": verdict["interaction"], "single_file": verdict["single_file"],
            "pass": verdict["interaction"],  # 单文件是扣分项，不作一票否决
            "notes": notes, "observed": obs}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+")
    ap.add_argument("--offline", action="store_true", help="阻断全部外部请求，验证单文件离线可用")
    ap.add_argument("--json")
    args = ap.parse_args()
    if not os.path.exists(EDGE):
        print(f"找不到 Edge：{EDGE}", file=sys.stderr)
        return 2

    results = []
    for f in args.files:
        mode = "离线" if args.offline else "联网"
        print(f"\n=== S4 harness（{mode}）· {os.path.relpath(f, REPO)} ===")
        r = run_case(f, args.offline)
        for n in r["notes"]:
            print("    " + n)
        print(f"    → 交互正确性 {'PASS' if r['interaction'] else 'FAIL'} · "
              f"单文件零依赖 {'PASS' if r['single_file'] else 'FAIL（工程严谨性扣分项）'}")
        results.append(r)

    if args.json:
        json.dump(results, open(args.json, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        print(f"\n结果已写入 {args.json}")
    ok = sum(1 for r in results if r["interaction"])
    sf = sum(1 for r in results if r["single_file"])
    print(f"\n汇总：交互正确性 {ok}/{len(results)} · 单文件零依赖 {sf}/{len(results)}")
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
