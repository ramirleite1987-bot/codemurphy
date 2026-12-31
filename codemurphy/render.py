"""Render reports without letting model text become active markup."""
from html import escape
import re
import unicodedata
from urllib.parse import quote

from .causes import request_causes
from .redact import redact

# The publisher's reason when only these findings hold the approval back. The notice shows them in its place.
UNCONFIRMED = "Unconfirmed serious findings require manual review before approval"
# At most this many on the PR; the summary of the run has them all.
_NOTICE_FINDINGS = 5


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


_PT_REASONS = {
    "still reported by this review": "ainda apontado nesta revisão",
    "unresolved reviewer thread": "comentário de revisor ainda não resolvido",
    "answered, needs a check": "respondido, aguardando verificação",
    "no reply and the line did not change": "sem resposta e a linha não mudou",
    "too many threads to re-check": "comentários demais para verificar",
    "re-check failed": "a verificação falhou",
    "the re-check gave no answer": "a verificação não respondeu",
    "not addressed": "não resolvido",
}
_THREAD_URL = re.compile(r"https://github\.com/[A-Za-z0-9_.\-/]+(#discussion_r[0-9]+)?\Z")


def approval_lines(approval, *, pt=False):
    """Score and earlier threads behind a score-based verdict, as Markdown lines."""
    threads = approval["threads"]
    states = threads["states"]
    done = sum(states.get(k, 0) for k in ("resolved", "fixed", "answered"))
    if pt:
        lines = [f"**Score:** {approval['score']}/100 (mínimo {approval['min_score']}) · "
                 f"{approval['findings']} achado(s) publicável(is)."]
        if not threads["checked"]:
            lines.append("**Comentários anteriores:** não foi possível consultá-los.")
        elif threads["total"]:
            lines.append(f"**Comentários anteriores:** {done} de {threads['total']} resolvidos, corrigidos ou respondidos.")
    else:
        lines = [f"**Score:** {approval['score']}/100 (minimum {approval['min_score']}) · "
                 f"{approval['findings']} publishable finding(s)."]
        if not threads["checked"]:
            lines.append("**Earlier comments:** could not be read.")
        elif threads["total"]:
            lines.append(f"**Earlier comments:** {done} of {threads['total']} resolved, fixed or answered.")
    for row in threads["pending"]:
        where = f"{plain(row['path'])}:{row['line']}" if row.get("path") else ""
        title = plain(row.get("title") or "")
        link = f" ([thread]({row['url']}))" if _THREAD_URL.fullmatch(str(row.get("url") or "")) else ""
        reason = row.get("reason") or ""
        reason = plain(_PT_REASONS.get(reason, reason) if pt else reason)
        lines.append(f"- {where} {title}{link}: {reason}".replace("-  ", "- "))
    return lines


def _not_reviewed(report, *, pt=False):
    """What this run did not read by choice, so that nobody takes it for reviewed now."""
    cov, lines = report.get("coverage") or {}, []
    if skipped := cov.get("skipped_files"):
        names = {"generated": "arquivo(s) gerado(s)", "tests": "arquivo(s) de teste"} if pt else {
            "generated": "generated file(s)", "tests": "test file(s)"}
        files = (" e " if pt else " and ").join(f"{count} {names[kind]}" for kind, count in skipped.items())
        lines.append(f"Fora da revisão por `review.skip_files`: {files}, com {cov['skipped_lines']} linhas alteradas." if pt
                     else f"Left out by `review.skip_files`: {files}, with {cov['skipped_lines']} changed lines.")
    if count := cov.get("reused_files"):
        since = report["reuse"]["since"][:12]
        lines.append(f"{count} arquivo(s) sem mudança desde a revisão do commit {since} ({cov['reused_lines']} linhas "
                     "alteradas): vale o resultado de lá, sem achados." if pt else
                     f"{count} file(s) unchanged since the review of commit {since} ({cov['reused_lines']} changed lines) "
                     "keep its result, with no findings.")
    return lines


def verdict_summary(report, findings, posted):
    """Keep model diagnostics in the run summary, separate from the PR decision."""
    pt = report.get("language", "").casefold().startswith(("pt", "portugu"))
    approval = report.get("approval")
    approve = approval["event"] == "APPROVE" if approval else not findings
    if pt:
        decision = "Aprovado" if approve else "Alterações solicitadas"
        if findings:
            detail = f"Mostrei {posted} de {findings} achados nas linhas alteradas."
        elif approve:
            detail = "Nenhum achado atingiu os critérios de bloqueio do projeto."
        else:
            detail = "Nenhum achado novo, mas há comentários anteriores pendentes."
    else:
        decision = "Approved" if approve else "Changes requested"
        if findings:
            detail = f"Showing {posted} of {findings} findings inline."
        elif approve:
            detail = "No findings met this project's blocking criteria."
        else:
            detail = "No new findings, but earlier comments are still open."
    lines = [f"### CodeMurphy · {decision}", "", detail]
    if approval:
        lines += [""] + approval_lines(approval, pt=pt)
    if disproved := _disproved(report, serious=True):
        count = len(disproved)
        lines += ["", f"O segundo revisor descartou {count} achado(s) grave(s) e mostrou a linha que desmente cada um:" if pt else
                  f"The second reviewer dismissed {count} serious finding(s) and showed the line that disproves each one:", "",
                  *_disproved_rows(disproved[:_NOTICE_FINDINGS], pt=pt)]
        if (more := count - _NOTICE_FINDINGS) > 0:
            lines.append(f"- Mais {more} no resumo da execução." if pt else f"- {more} more in the summary of the run.")
    for note in _not_reviewed(report, pt=pt):
        lines += ["", note]
    if report.get("warnings"):
        lines += ["", "Confira os avisos de contexto no resumo da execução." if pt else
                  "See the run summary for context warnings."]
    return "\n".join(lines) + "\n"


def _portuguese(language):
    return language.casefold().startswith(("pt", "portugu"))


def nothing_eligible(report):
    """True when the project's own path rules left every changed file out, so no model had anything to read."""
    cov = report.get("coverage") or {}
    left_out = cov.get("excluded_files", 0) + sum((cov.get("skipped_files") or {}).values())
    return report.get("mode") != "static" and bool(cov.get("files")) and cov["files"] == left_out


def _serious(issue):
    return issue["severity"] in ("high", "critical")


def _proposed(report):
    """The findings of the primary reviewer, before the second one looked at them."""
    return (report.get("candidates") or {}).get(report.get("primary"), ())


def _disproved(report, *, serious=False):
    """The findings the second reviewer dismissed, the worst first, each with its entry: a reason and a line of code."""
    entries = {entry["id"]: entry for entry in (report.get("verification") or {}).get("refuted", ())}
    return [(issue, entries[issue["id"]]) for issue in _proposed(report)
            if issue["id"] in entries and (_serious(issue) or not serious)]


def _disproved_rows(disproved, *, pt=False):
    for issue, entry in disproved:
        found = entry["evidence"]
        removed = (" (removida)" if pt else " (removed)") if found.get("side") == "LEFT" else ""
        reason = f": {plain(entry['reason'])}" if entry["reason"].strip() else "."
        code = found["quote"] if len(found["quote"]) <= 160 else found["quote"][:159] + "…"
        yield (f"- {plain(issue['path'])}:{issue['line']} · **{plain(issue['title'])}** ({plain(issue['severity'])}){reason} "
               f"{'Linha' if pt else 'Line'}: {plain(found['path'])}:{found['line']}{removed} · {plain(code)}")


def _unconfirmed(report):
    """The findings that hold an approval back until a person looks at them."""
    ids = set((report.get("verification") or {}).get("unresolved_ids", ()))
    return [issue for issue in _proposed(report) if issue["id"] in ids]


def _unconfirmed_reason(issues, source, pt):
    serious = all(map(_serious, issues))
    rows = [f"{len(issues)} achado(s){' grave(s)' if serious else ''} sem confirmação do segundo revisor. Podem estar errados: "
            "confira antes de aprovar." if pt else
            f"{len(issues)}{' serious' if serious else ''} finding(s) that the second reviewer did not confirm. They may be "
            "wrong: check them before approving."]
    for issue in issues[:_NOTICE_FINDINGS]:
        place = f"{plain(issue['path'])}:{issue['line']}"
        # A removed line is not in the reviewed commit, so there is nothing to link to.
        place = (f"[{place}](https://github.com/{source['repo']}/blob/{source['head']}/{quote(issue['path'])}"
                 f"#L{issue['line']})" if issue["side"] == "RIGHT" else f"{place} ({issue['side']})")
        rows.append(f"{place} · **{plain(issue['title'])}** ({plain(issue['severity'])} · {plain(issue['category'])}). "
                    f"{plain(issue['detail'])}")
    if (more := len(issues) - _NOTICE_FINDINGS) > 0:
        rows.append(f"Mais {more} no resumo da execução." if pt else f"{more} more in the summary of the run.")
    return "\n  - ".join(rows)


def _failed_requests(failed, requests, errors, pt, *, second=False):
    text = (f"{failed} de {requests} chamadas ao {'segundo revisor' if second else 'modelo'} falharam" if pt else
            f"{failed} of {requests} {'requests to the second reviewer' if second else 'model requests'} failed")
    causes = "; ".join(request_causes(errors, pt))
    return f"{text}: {causes}." if causes else f"{text}."


def notice_reasons(report, language="English", *, fallback=None):
    """Why a run ended without a review, from the facts in its report. `fallback` is the publisher's own reason."""
    pt = _portuguese(language)
    if limited := report.get("limited"):
        lines, limit = limited["changed_lines"], limited["max_changed_lines"]
        return [f"O PR muda {lines} linhas nos arquivos revisáveis, acima do limite de {limit} "
                "(`review.max_changed_lines`). O modelo não foi chamado." if pt else
                f"The PR changes {lines} lines in reviewable files, above the limit of {limit} "
                "(`review.max_changed_lines`). The model was not called."]
    cov = report.get("coverage") or {}
    if nothing_eligible(report):
        more = cov.get("skipped_files")
        rules = "`review.include`" + (", `review.exclude`" if more else "") + (" e " if pt else " and ") + (
            "`review.skip_files`" if more else "`review.exclude`")
        return [f"Nenhum dos {cov['files']} arquivo(s) deste PR entra na revisão pelas regras {rules} do projeto. "
                "O modelo não foi chamado." if pt else
                f"None of the {cov['files']} file(s) in this PR is covered by the project's {rules} rules. "
                "The model was not called."]
    reasons = []
    done, total = cov.get("reviewed_lines", 0) + cov.get("reused_lines", 0), cov.get("eligible_lines", 0)
    if done < total:
        reasons.append(f"Só {done} de {total} linhas alteradas couberam na revisão." if pt else
                       f"Only {done} of {total} changed lines fit in the review.")
    if count := cov.get("unreviewable_files"):
        reasons.append(f"{count} arquivo(s) sem diff de texto disponível no GitHub." if pt else
                       f"{count} file(s) have no text diff available from GitHub.")
    models = (report.get("models") or {}).values()
    failed, requests = (sum(m.get(key) or 0 for m in models) for key in ("failed_requests", "requests"))
    if failed:
        reasons.append(_failed_requests(failed, requests, [x for m in models for x in m.get("errors") or ()], pt))
    verification = report.get("verification") or {}
    if failed := verification.get("failed_requests"):
        reasons.append(_failed_requests(failed, verification["requests"], verification.get("errors") or (), pt, second=True))
    if rejected := ((report.get("models") or {}).get(report.get("primary")) or {}).get("rejected"):
        reasons.append(f"{rejected} achado(s) do modelo vieram sem evidência válida no diff." if pt else
                       f"{rejected} model finding(s) had no valid evidence in the diff.")
    if not reasons and fallback:
        reasons.append(_unconfirmed_reason(_unconfirmed(report), report["source"], pt) if fallback == UNCONFIRMED else
                       plain(fallback))
    if clean := len(report.get("clean_files") or ()):
        reasons.append(f"{clean} arquivo(s) já revisado(s) sem achados ficam guardados: a próxima execução continua do que "
                       "falta." if pt else
                       f"{clean} file(s) already reviewed without findings are kept: the next run goes on with the rest.")
    return reasons


def notice(head, reasons, *, language="English", run_url=None, findings=0):
    """PR comment for a commit that got no review, so silence is never read as approval."""
    pt = _portuguese(language)
    lines = ["### CodeMurphy · " + ("Revisão não concluída" if pt else "Review not completed"), "",
             f"O commit {head[:12]} não recebeu veredito. Isto não é uma aprovação." if pt else
             f"Commit {head[:12]} got no verdict. This is not an approval.", "", *(f"- {reason}" for reason in reasons)]
    if findings:
        lines += ["", f"{findings} achado(s) desta execução não foram publicados." if pt else
                  f"{findings} finding(s) from this run were not posted."]
    if run_url:
        lines += ["", f"[{'Ver a execução' if pt else 'See the run'}]({run_url})"]
    return "\n".join(lines) + "\n"


def notice_done(head, *, language="English"):
    pt = _portuguese(language)
    return ("### CodeMurphy\n\n" + (f"Revisão concluída no commit {head[:12]}." if pt else
                                     f"Review completed at commit {head[:12]}.") + "\n")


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
    lines += _not_reviewed(report)
    if reason := (report.get("reuse") or {}).get("reason"):
        lines.append(f"Every file was reviewed: {plain(reason)}.")
    if scope := report.get("incremental"):
        if scope["mode"] == "delta":
            lines.append(f"Incremental review since `{scope['since'][:12]}`: {scope['files']} changed files; "
                         f"{scope['unchanged_files']} PR files unchanged since then were not reviewed again.")
        else:
            lines.append(f"Full review: {plain(scope['reason'])}.")
    if size := cov.get("batch_chars"):
        lines.append(f"The change did not fit in batches of the configured size, so each one had up to {size} characters.")
    if cov["partial"]:
        lines.append("**Partial diff:** Some changes could not be reviewed.")
    if report["mode"] == "static":
        lines.append("Deterministic checks only.")
    if limited := report.get("limited"):
        lines.append(f"The PR changes {limited['changed_lines']} lines, above review.max_changed_lines "
                     f"({limited['max_changed_lines']}): models were not called.")
    if report.get("publication"):
        lines.append(f"GitHub review: {plain(report['publication'])}.")
    if (approval := report.get("approval")) and not (summary and report.get("private_context")):
        verdict = "approve" if approval["event"] == "APPROVE" else "request changes"
        lines += ["", f"Score-based verdict: **{verdict}**."] + approval_lines(approval)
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
            if split := stats.get("split_batches"):
                lines.append(f"\n{plain(model)}: {split} batch(es) got no answer as a whole and were reviewed in smaller parts.")
            if repeated := stats.get("repeated_requests"):
                lines.append(f"\n{plain(model)}: {repeated} request(s) got stuck and were sent again; what the first copy used is "
                             "unknown.")
            if reasons := stats.get("rejected_reasons"):
                labels = ", ".join(f"{plain(reason)}: {count}" for reason, count in reasons.items())
                lines.append(f"\n{plain(model)} rejected findings: {labels}.")
    primary = report["models"].get(report.get("primary"))
    if primary is not None:
        rejected, filtered = primary.get("rejected", 0), primary.get("filtered", 0)
        if primary["failed_requests"]:
            lines.append("\nPrimary review incomplete: one or more model requests failed.")
        elif nothing_eligible(report):
            rules = "`review.include`, `review.exclude` and `review.skip_files`" if cov.get("skipped_files") else (
                "`review.include` and `review.exclude`")
            lines.append(f"\nPrimary reviewer not called: {rules} leave out every changed file.")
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
        if not (summary and report["private_context"]):
            for issue in _unconfirmed(report):
                lines.append(f"\nManual review required at {plain(issue['path'])}:{issue['line']} "
                             f"({issue['side']}) · {plain(issue['title'])}")
        if not verification["requests"]:
            lines.append(f"\nVerifier ({reviewer}) not called: no eligible primary findings.")
        else:
            lines.append(f"\nSecond review ({reviewer}): "
                         f"{verification['confirmed']}/{verification['checked']} confirmed, "
                         f"{verification['failed_requests']} failed batches, {verification['withheld']} beyond the cap.")
            if repeated := verification.get("repeated_requests"):
                lines.append(f"{repeated} request(s) got stuck and were sent again.")
            if verification.get("unproven_ids"):
                lines.append(f"{len(verification['unproven_ids'])} of the kept findings could not be proved or disproved.")
            if verification.get("unclear_ids"):
                lines.append(f"The answer about {len(verification['unclear_ids'])} finding(s) was not clear, so they count as "
                             "not confirmed.")
            if verification.get("refuted"):
                lines.append(f"{len(verification['refuted'])} finding(s) were disproved by a line of the code.")
                # In comment mode the summary goes to the PR, where a dismissed finding is only noise.
                if not summary or "unresolved_ids" in verification and not report["private_context"]:
                    lines += ["", *_disproved_rows(_disproved(report)), ""]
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
