"""Render reports without letting model text become active markup."""
from html import escape
import re
import unicodedata

from .redact import redact


def safe_replacement(line, code):
    """Only a whole, single added line can be offered as an editable GitHub suggestion."""
    def indent(text):
        return text[:len(text) - len(text.lstrip())]

    if (line.kind != "+" or line.secret or not isinstance(code, str) or not 0 < len(code) <= 500
            or not code.strip() or code.strip() == line.text.strip()
            or indent(code) != indent(line.text)):
        return False
    return (all(c == "\t" or c.isprintable() for c in code)
            and not any(marker in code for marker in ("```", "<!--", "-->"))
            and "[REDACTED" not in code and "[REDACTED" not in line.text and redact(code) == code)


def plain(value):
    text = "".join(c for c in redact(str(value)) if unicodedata.category(c) not in ("Cc", "Cf", "Cs")
                   or c in ("\n", "\t"))
    text = " ".join(text.split()).replace("@", "＠").replace("#", "＃")
    text = re.sub(r"(?i)\b(https?|ftp|mailto):", r"\1：", text)
    text = re.sub(r"(?i)\bwww\.", "www．", text)
    return re.sub(r"([\\`*_\[\]{}()!|~+.-])", r"\\\1", escape(text, quote=False))


def comment(issue, *, language="English", compact=False):
    pt = language.casefold().startswith(("pt", "portugu"))
    trigger, impact, fix, check, refs = (
        ("Gatilho", "Impacto", "Correção sugerida", "Como verificar", "Referências") if pt else
        ("Trigger", "Impact", "Suggested change", "How to verify", "References"))
    categories = f"{plain(issue['severity'])} · {plain(issue['category'])}"
    body = f"**{plain(issue['title'])}** ({categories})"
    if compact and issue.get("trigger"):
        body += f"\n\n{plain(issue['trigger'])} {plain(issue['impact'])}"
        body += f"\n\n**{fix}** · {plain(issue['suggestion'])}"
        body += f"\n\n**{check}** · {plain(issue['verification'])}"
        if issue.get("before_behavior"):
            label = "Antes da mudança" if pt else "Before the change"
            body += f"\n\n<details><summary>{label}</summary>\n\n{plain(issue['before_behavior'])}\n\n</details>"
    elif issue.get("trigger"):
        fields = [(trigger, "trigger"), (impact, "impact"), (fix, "suggestion"), (check, "verification")]
        if issue.get("before_behavior"):
            fields.insert(1, ("Antes da mudança" if pt else "Before the change", "before_behavior"))
        body += "".join(f"\n\n**{label}:** {plain(issue[key])}" for label, key in fields)
    else:
        body += f"\n\n{plain(issue['detail'])}\n\n**{fix}:** {plain(issue['suggestion'])}"
    if issue["citations"]:
        entries = [f"{plain(c['repo'])}/{plain(c['path'])}:{c['line']} ({c['commit'][:12]})"
                   for c in issue["citations"]]
        body += f"\n\n**{refs}:** " + ", ".join(entries)
    return body


def verdict_summary(report, findings, posted):
    """Keep model diagnostics in the run summary, separate from the PR decision."""
    pt = report.get("language", "").casefold().startswith(("pt", "portugu"))
    if pt:
        decision = "Alterações solicitadas" if findings else "Aprovado"
        detail = (f"Mostrei {posted} de {findings} achados nas linhas alteradas." if findings
                  else "Nenhum achado atingiu os critérios de bloqueio do projeto.")
    else:
        decision = "Changes requested" if findings else "Approved"
        detail = (f"Showing {posted} of {findings} findings inline." if findings
                  else "No findings met this project's blocking criteria.")
    lines = [f"### CodeMurphy · {decision}", "", detail]
    if report.get("warnings"):
        lines.append("Confira os avisos de contexto no resumo da execução." if pt
                     else "See the run summary for context warnings.")
    return "\n".join(lines) + "\n"


def markdown(report, *, summary=False, issues=None):
    lines = ["## CodeMurphy"]
    if report.get("skipped"):
        return "\n".join([*lines, "", f"Skipped: {plain(report['skipped'])}.", ""])
    cov = report["coverage"]
    lines += ["", f"Prepared {cov['reviewed_lines']}/{cov['eligible_lines']} eligible changed lines "
              f"across {cov['files']} changed files; {cov['excluded_files']} excluded files, "
              f"{cov['unreviewable_files']} files without text hunks.",
              f"Context: {report['context_used']}/{report['context_available']} references selected.",
              f"Run: `{report['run_id']}`"]
    if scope := report.get("incremental"):
        if scope["mode"] == "delta":
            lines.append(f"Incremental review since `{scope['since'][:12]}`: {scope['files']} changed files; "
                         f"{scope['unchanged_files']} PR files unchanged since then were not reviewed again.")
        else:
            lines.append(f"Full review: {plain(scope['reason'])}.")
    if cov["partial"]:
        lines.append("**Partial diff:** Some changes could not be reviewed.")
    if report["mode"] == "static":
        lines.append("Deterministic checks only.")
    if limited := report.get("limited"):
        lines.append(f"The PR changes {limited['changed_lines']} lines, above review.max_changed_lines "
                     f"({limited['max_changed_lines']}): models were not called.")
    if report.get("publication"):
        lines.append(f"GitHub review: {plain(report['publication'])}.")
    if report["models"]:
        lines += ["", "| Reviewer | Eligible proposals | Failed batches | Tokens in / out | Billed USD | Est. USD | p95 request |",
                  "| --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
        for model, stats in report["models"].items():
            def show(val):
                return "—" if val is None else str(val)
            cost = stats["estimated_usd"]
            billed = stats.get("billed_usd")
            ms = stats["p95_latency_ms"]
            lines.append(f"| {plain(model)} | {stats['findings']} | {stats['failed_requests']}/{stats['requests']} | "
                         f"{show(stats['input_tokens'])} / {show(stats['output_tokens'])} | "
                         f"{'—' if billed is None else f'{billed:.6f}'} | "
                         f"{'—' if cost is None else f'{cost:.6f}'} | {'—' if ms is None else f'{ms:.0f} ms'} |")
        for model, stats in report["models"].items():
            if stats["errors"]:
                lines.append(f"\n{plain(model)}: {', '.join(plain(x) for x in stats['errors'])}.")
            if reasons := stats.get("rejected_reasons"):
                labels = ", ".join(f"{plain(reason)}: {count}" for reason, count in reasons.items())
                lines.append(f"\n{plain(model)} rejected findings: {labels}.")
    primary = report["models"].get(report.get("primary"))
    if primary is not None:
        rejected, filtered = primary.get("rejected", 0), primary.get("filtered", 0)
        if primary["failed_requests"]:
            lines.append("\nPrimary review incomplete: one or more model requests failed.")
        elif not primary["requests"]:
            lines.append("\nPrimary reviewer not called: no eligible batches.")
        elif not (primary["findings"] or rejected or filtered):
            lines.append("\nThe primary reviewer returned no proposals.")
        if rejected or filtered:
            lines.append(f"\nBefore verification: {rejected} rejected for invalid evidence or format, "
                         f"{filtered} filtered by policy.")
    if report.get("verification_skipped") == "no_matching_paths":
        lines.append("\nSecond review skipped because no changed path matched `review.verify_paths`.")
    if verification := report.get("verification"):
        reviewer = plain(verification['reviewer'])
        if escalated := verification.get("escalated_ids"):
            lines.append(f"\nSent {len(escalated)} serious findings below the confidence threshold for verification.")
        if unresolved := set(verification.get("unresolved_ids", ())):
            if not (summary and report["private_context"]):
                for issue in report["candidates"][report["primary"]]:
                    if issue["id"] in unresolved:
                        lines.append(f"\nManual review required at {plain(issue['path'])}:{issue['line']} "
                                     f"({issue['side']}) · {plain(issue['title'])}")
        if not verification["requests"]:
            lines.append(f"\nVerifier ({reviewer}) not called: no eligible primary findings.")
        else:
            lines.append(f"\nSecond review ({reviewer}): "
                         f"{verification['confirmed']}/{verification['checked']} confirmed, "
                         f"{verification['failed_requests']} failed batches, {verification['withheld']} beyond the cap.")
            if (billed := verification.get("billed_usd")) is not None:
                lines.append(f"Second review billed: USD {billed:.6f}.")
        if report["mode"] == "compare":
            lines.append("\nComparison reviewers propose independently; only primary findings go through verification.")
    if summary and report["private_context"]:
        lines.append("\nFindings and paths are omitted because private linked context was loaded.")
        return "\n".join(lines) + "\n"
    for warning in report["warnings"]:
        lines.append(f"\nContext: {plain(warning)}.")
    if issues is None:
        issues = report["findings"]
    if summary:
        if issues:
            lines.append(f"\n{len(issues)} validated finding(s).")
        return "\n".join(lines) + "\n"
    for item in issues:
        lines += ["", f"### {plain(item['path'])}:{item['line']} ({item['side']})", "",
                  comment(item, language=report.get("language", "English")), "", "Reviewers: " + ", ".join(plain(x) for x in item["sources"]),
                  f"Finding ID: `{item['id']}`"]
    if not issues and (report.get("verification") or {}).get("unresolved_ids"):
        lines.append("\nApproval suspended pending manual review of serious findings.")
    elif not issues:
        lines.append("\nNo findings met the review policy.")
    return "\n".join(lines) + "\n"
