from collections import Counter
import csv
import json
import xml.etree.ElementTree as ET
from statistics import mean
from .runner import save


def report(folder, rows):
    failures = {}
    for r in rows:
        task_dir = folder / "tasks" / r["task"]
        verification = task_dir / "verification.json"
        if r["reward"] is None or not verification.exists():
            continue
        rewards = json.loads(verification.read_text("utf-8"))
        for key in ("tests_passed", "tests_total"):
            r[key] = rewards.get(key)
        xml = task_dir / "trial/verifier/results.xml"
        if xml.exists():
            try:
                for case in ET.parse(xml).iter("testcase"):
                    for node in case:
                        if node.tag in ("failure", "error"):
                            failures.setdefault(r["task"], []).append(
                                (case.get("name"), node.get("message", "").split("\n")[0][:220]))
            except ET.ParseError:
                print(f"Could not read optional test details from {xml}")
    scored = [r for r in rows if r["reward"] is not None]
    def stats(items):
        return dict(n=len(items), mean_reward=mean(r["reward"] for r in items) if items else None,
                    perfect_rate=sum(r["reward"] == 1 for r in items) / len(items) if items else None)
    summary = dict(total=len(rows), scored=len(scored), **stats(scored),
                   tokens=sum(r["tokens"] or 0 for r in rows),
                   tools=sum(r["tools"] or 0 for r in rows),
                   mean_seconds=round(mean(r["seconds"] for r in rows), 2),
                   errors=Counter(r["error"].partition(":")[0] for r in rows if r["error"]),
                   by_difficulty={d: stats([r for r in scored if r["difficulty"] == d])
                                  for d in ("easy", "medium", "hard")})
    save(folder / "summary.json", summary)
    fields = ["task", "category", "difficulty", "status", "reward", "tests_passed", "tests_total",
              "tokens", "tools", "seconds", "error"]
    with (folder / "summary.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    def fmt(x):
        return "—" if x is None else f"{x:.3f}"
    lines = ["# WorkBuddy Code 评测结果", "",
             f"官方评分完成 {len(scored)}/{len(rows)} 题，平均 Reward {fmt(summary['mean_reward'])}，"
             f"满分比例 {fmt(summary['perfect_rate'])}。未评分题不计入均值。", "",
             f"已记录 {summary['tokens']} tokens，工具调用 {summary['tools']} 次，"
             f"平均每题 {summary['mean_seconds']} 秒（含环境和评分）。", "",
             "| 题目 | 难度 | 状态 | Reward | 官方测试 | Tokens | 工具次数 | 秒 |",
             "|---|---|---|---:|---:|---:|---:|---:|"]
    for r in rows:
        tests = f"{r['tests_passed']}/{r['tests_total']}" if r.get("tests_total") else "—"
        lines.append(f"| [{r['task']}](tasks/{r['task']}/result.json) | {r['difficulty']} | "
                     f"{r['status']} | {fmt(r['reward'])} | {tests} | {r['tokens']} | {r['tools']} | {r['seconds']} |")
    for task, cases in failures.items():
        lines.extend(["", f"## {task} 未通过的官方测试", "",
                      f"[提交补丁](tasks/{task}/changes.patch) · [官方日志](tasks/{task}/trial/verifier/test_output.txt)", ""])
        lines.extend(f"- `{name}` {message}" for name, message in cases)
    lines.extend(["", "## 各难度平均 Reward", ""])
    for level, item in summary["by_difficulty"].items():
        lines.append(f"- {level}（{item['n']} 题） {fmt(item['mean_reward'])}")
    for r in rows:
        if r["error"]:
            lines.extend(["", f"### {r['task']}", "", "    " + r["error"].replace("\n", "\n    ")])
    (folder / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))
