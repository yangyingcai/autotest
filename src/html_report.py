# -*- coding: utf-8 -*-
"""
HTML报告生成器（自包含单文件）
================================
- 截图以 base64 内嵌到对应用例步骤行下方，双击可放大
- 内嵌样式，无外部依赖，直接浏览器打开即可查看/归档/邮件转发
- 与 report_xxx.json 同名生成 report_xxx.html，JSON仍为机器校验主格式
"""
from __future__ import annotations

import base64
import html
import os
from datetime import datetime
from typing import List

CSS = """
:root { --pass:#1a7f37; --fail:#c0392b; --muted:#6a737d; --line:#d8dee4; }
* { box-sizing: border-box; }
body { font-family: "Microsoft YaHei", "PingFang SC", sans-serif; margin: 0;
       background: #f5f7fa; color: #24292f; }
.wrap { max-width: 1180px; margin: 0 auto; padding: 24px 20px 60px; }
h1 { font-size: 22px; margin: 0 0 4px; }
h2 { font-size: 17px; margin: 28px 0 10px; border-left: 4px solid #3572b0; padding-left: 8px; }
.meta { color: var(--muted); font-size: 13px; margin-bottom: 16px; }
.cards { display: flex; gap: 12px; flex-wrap: wrap; margin: 14px 0 6px; }
.card { background: #fff; border: 1px solid var(--line); border-radius: 10px;
        padding: 12px 18px; min-width: 130px; text-align: center; }
.card .n { font-size: 26px; font-weight: 700; }
.card .l { font-size: 12px; color: var(--muted); }
table { border-collapse: collapse; width: 100%; background: #fff; font-size: 13px; }
th, td { border: 1px solid var(--line); padding: 6px 9px; text-align: left;
         vertical-align: top; }
th { background: #696969; color: #fff; font-weight: 600; white-space: nowrap; }
tr.pass td.verdict { color: var(--pass); font-weight: 700; }
tr.fail td.verdict { color: var(--fail); font-weight: 700; }
.case { background: #fff; border: 1px solid var(--line); border-radius: 10px;
        margin: 14px 0; overflow: hidden; }
.case-h { display: flex; align-items: center; gap: 10px; padding: 10px 14px;
           background: #eef1f5; border-bottom: 1px solid var(--line); flex-wrap: wrap; }
.case-h .cid { font-weight: 700; }
.case-h .tag { background: #3572b0; color: #fff; border-radius: 4px;
               font-size: 11px; padding: 1px 7px; }
.case-h .v { margin-left: auto; font-weight: 700; }
.case-h .v.p { color: var(--pass); } .case-h .v.f { color: var(--fail); }
details summary { cursor: pointer; padding: 6px 14px; font-size: 13px;
                  color: #3572b0; user-select: none; }
.shot-row { background: #fbfcfd; }
.shot-cell { padding: 8px 14px 14px; }
.shot { max-width: 46%; border: 1px solid var(--line); border-radius: 6px;
        margin: 4px 6px 4px 0; cursor: zoom-in; display: inline-block;
        background: #101016; }
.shot img { max-width: 100%; display: block; border-radius: 5px; }
.shot .cap { color: #555; font-size: 11px; padding: 3px 6px; background: #fff;
             border-top: 1px solid var(--line); white-space: nowrap; overflow: hidden;
             text-overflow: ellipsis; max-width: 100%; }
.evi { padding: 4px 14px 10px; font-size: 12.5px; color: #444; }
.evi b { color: #24292f; }
.lat { font-family: Consolas, monospace; }
footer { margin-top: 30px; color: var(--muted); font-size: 12px; text-align: center; }
.overlay { display: none; position: fixed; inset: 0; background: rgba(0,0,0,.82);
           z-index: 99; cursor: zoom-out; }
.overlay img { position: absolute; top: 50%; left: 50%; transform: translate(-50%,-50%);
               max-width: 96vw; max-height: 96vh; border-radius: 6px; }
"""


def _img_b64(path: str) -> str:
    with open(path, "rb") as f:
        return base64.b64encode(f.read()).decode("ascii")


def _e(s) -> str:
    return html.escape(str(s if s is not None else ""))


def write_html_report(results, out_dir: str, meta: dict, md_name: str) -> str:
    """生成自包含HTML报告（截图base64内嵌）"""
    n_pass = sum(1 for r in results if r.passed)
    n_total = len(results)
    n_steps = sum(len(r.steps) for r in results)
    n_steps_pass = sum(1 for r in results for s in r.steps if s.passed)
    shots_total = sum(len(r.evidence.get("shots_manifest", [])) for r in results)
    neg = [r for r in results if r.case_type == "SELFTEST_NEG"]

    h = ['<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">',
         '<meta name="viewport" content="width=device-width,initial-scale=1">',
         f"<title>IC_AUTOTEST 自动化测试报告 {datetime.now():%Y%m%d}</title>",
         f"<style>{CSS}</style></head><body><div class='wrap'>",
         "<h1>IC_AUTOTEST 自动化测试报告</h1>",
         f"<div class='meta'>测试时间 {datetime.now():%Y-%m-%d %H:%M:%S} · "
         f"CAN {_e(meta.get('interface'))} @ {_e(meta.get('bitrate'))}bps · "
         f"检测模式 {_e(meta.get('ui_mode'))} · 耗时 {_e(meta.get('duration_s'))}s · "
         f"机器校验 <code>python verify_report.py {md_name.replace('.md', '.json')}</code></div>"]

    # ---- 汇总卡片 ----
    rate = (n_pass / n_total * 100) if n_total else 0
    h.append("<div class='cards'>"
             f"<div class='card'><div class='n'>{n_total}</div><div class='l'>用例总数</div></div>"
             f"<div class='card'><div class='n' style='color:var(--pass)'>{n_pass}</div>"
             f"<div class='l'>通过</div></div>"
             f"<div class='card'><div class='n' style='color:var(--fail)'>{n_total - n_pass}</div>"
             f"<div class='l'>失败</div></div>"
             f"<div class='card'><div class='n'>{rate:.0f}%</div><div class='l'>通过率</div></div>"
             f"<div class='card'><div class='n'>{n_steps}</div><div class='l'>步骤总数({n_steps_pass}通过)</div></div>"
             f"<div class='card'><div class='n'>{shots_total}</div><div class='l'>截图证据(哈希校验)</div></div>"
             "</div>")

    # ---- 自证状态条 ----
    neg_ok = all(r.passed for r in neg) if neg else None
    h.append("<h2>报告自证状态</h2><table><tr>"
             "<th>阴性对照(断言有效性)</th><th>截图SHA256</th><th>双源延迟</th><th>时钟校准</th></tr><tr>")
    h.append("<td>" + ("✅ 全部按预期失败" if neg_ok else ("❌ 未通过" if neg_ok is False else "⚠️ 未包含")) + "</td>")
    h.append(f"<td>{shots_total}张, 见JSON manifest (verify_report.py V1复核)</td>")
    lat_items = [i for r in results for i in r.evidence.get("items", []) if i.get("kind") == "cross"]
    lmax = max((i.get("latency_ms", 0) for i in lat_items), default=0)
    h.append(f"<td>{len(lat_items)}条, 最大{lmax:.0f}ms</td>" if lat_items else "<td>—</td>")
    cal = [i for r in results for i in r.evidence.get("items", []) if i.get("kind") == "calib"]
    h.append("<td>" + ("、".join(f"{i.get('error_ms',0):.0f}ms" for i in cal) if cal else "—") + "</td>")
    h.append("</tr></table>")

    # ---- 用例卡片 ----
    h.append("<h2>用例执行明细（截图随步骤展示）</h2>")
    # 建立步骤号→截图列表映射（来自manifest+items, 以items的shot为准含路径）
    for r in results:
        v = "p" if r.passed else "f"
        h.append("<div class='case'>")
        h.append(f"<div class='case-h'><span class='cid'>{_e(r.case_id)}</span>"
                 f"<span>{_e(r.name)}</span><span class='tag'>{_e(r.case_type)}/{_e(r.level)}</span>"
                 f"<span class='v {v}'>{'✅ P' if r.passed else '❌ F'}</span></div>")
        # 步骤表
        h.append("<table><tr><th style='width:34px'>#</th><th style='width:30%'>操作</th>"
                 "<th style='width:24%'>期望</th><th style='width:44px'>结果</th><th>实际</th></tr>")
        # 收集本用例截图: step_no -> [(path, desc)]
        shots_by_step = {}
        for it in r.evidence.get("items", []):
            if it.get("kind") == "shot" and it.get("shot_path"):
                shots_by_step.setdefault(int(it.get("step_no", 0)), []).append(
                    (it["shot_path"], it.get("desc", "")))
        for s in r.steps:
            cls = "pass" if s.passed else "fail"
            h.append(f"<tr class='{cls}'><td>{s.index}</td><td>{_e(s.action)}</td>"
                     f"<td>{_e(s.expect)}</td><td class='verdict'>{'✅' if s.passed else '❌'}</td>"
                     f"<td>{_e(s.detail)}</td></tr>")
            # 截图紧跟其后
            for path, desc in shots_by_step.get(s.index, []):
                abs_p = os.path.join(out_dir, path.replace("/", os.sep))
                if not os.path.isfile(abs_p):
                    continue
                h.append(f"<tr class='shot-row'><td></td><td colspan='4' class='shot-cell'>")
                try:
                    b64 = _img_b64(abs_p)
                    h.append(f"<span class='shot' onclick=\"document.getElementById('zoom').style.display='flex';"
                             f"document.getElementById('zoomimg').src=this.querySelector('img').src\">"
                             f"<img src='data:image/png;base64,{b64}' alt='shot'>"
                             f"<div class='cap'>🖼 {_e(desc)[:90]}</div></span>")
                except Exception:                     # noqa: BLE001
                    pass
                h.append("</td></tr>")
        h.append("</table>")
        # 弹窗事件流 + 交叉验证
        evi_bits = []
        if r.popup_events:
            evi_bits.append("<b>弹窗事件流：</b>" + _e("; ".join(r.popup_events)))
        cross = [i for i in r.evidence.get("items", []) if i.get("kind") == "cross"]
        if cross:
            lines = "; ".join(
                f"{_e(i.get('desc','').split('(')[-1].rstrip(')'))}" for i in cross)
            evi_bits.append(f"<b>CAN↔弹窗交叉：</b><span class='lat'>{_e(lines)}</span>")
        frames = r.evidence.get("frames", [])
        if frames:
            fl = ", ".join(f"{_e(f['msg'])}.{_e(f['signal'])}={_e(f['value'])}@{f['t_ms']:.0f}ms"
                           for f in frames[:6])
            evi_bits.append(f"<b>CAN帧记录：</b><span class='lat'>{_e(fl)}</span>")
        if evi_bits:
            h.append(f"<div class='evi'>{'<br>'.join(evi_bits)}</div>")
        h.append("</div>")

    h.append("</div>")
    # 图片放大层
    h.append("<div class='overlay' id='zoom' onclick=\"this.style.display='none'\">"
             "<img id='zoomimg' src=''></div>")
    h.append(f"<footer>IC_AUTOTEST 自动化测试框架 V1.1 · "
             f"自包含HTML报告(截图base64内嵌) · {datetime.now():%Y-%m-%d %H:%M}</footer>")
    h.append("</body></html>")

    html_path = os.path.join(out_dir, md_name.replace(".md", ".html"))
    with open(html_path, "w", encoding="utf-8") as f:
        f.write("\n".join(h))
    return html_path
