"""Claire Bible command-line interface entrypoint.

Provides commands for knowledge ingestion, extraction, graph maintenance,
multi-theme database management, presentations, and background operations.

Command Groups:
  System & Health:       preflight, doctor, telemetry, support-bundle, request-latency, health, liveness, migrate, status, repo, stats
  Providers & Themes:    providers, theme
  Services & Daemons:    bot, serve-api, recover-loop, refresh-loop, expand-loop
  Ingestion & Search:    ingest, search
  Plugins:               plugin
  Presentations:         presentation
  Reprocess & Backfill:  reprocess, regenerate, summary-regenerate, reextract, backfill-detail, backfill-summary, backfill-images, recompile-html, video-reprocess
  Formats & Truncation:  format-status, format-migrate, artifact-migrate, truncation-status, truncation-backfill, stt-scan, stt-backfill, media
  Queues & Workers:      queue, replay-failed, recover-run, refresh-mark, refresh-run, expand-run, expand-shadow, pair-review, alias-correction, doc-merge
  Document Management:   doc, doc-title, watch, share, auth
  Graph & Entities:      link-relations, re-embed, entity, export-graph, import-graph
  Maintenance & Purge:   recanonicalize, purge, audit
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .core import ids
from .core.config import Settings, get_settings
from .ontology.base import Entity
from .store import db as dbm
from .store.vectors import probe_sqlite_vec


EXECUTION_SURFACE_KEY = "CLAIRE_EXECUTION_SURFACE"
ADVANCED_APPLY_SUBCOMMANDS: frozenset[str] = frozenset({"tbox-reconcile", "recanonicalize", "idp-migrate-issuer"})
ADVANCED_ALWAYS_SUBCOMMANDS: frozenset[str] = frozenset({"reextract"})


def cli_surface_command(subcommand: str, *args: str, apply: bool = False) -> str:
    """Return a command hint formatted for the current execution surface."""
    surface = os.environ.get(EXECUTION_SURFACE_KEY, "").strip()
    needs_advanced = (subcommand in ADVANCED_ALWAYS_SUBCOMMANDS) or (
        apply
        and (
            subcommand in ADVANCED_APPLY_SUBCOMMANDS
            or any(str(a).startswith("--apply") for a in args)
        )
    )
    if surface == "cb-manuscript-dev-app":
        prefix = "./cb-manuscript dev app --advanced" if needs_advanced else "./cb-manuscript dev app"
    elif surface == "cb-manuscript-app":
        prefix = "./cb-manuscript app --advanced" if needs_advanced else "./cb-manuscript app"
    else:
        prefix = "claire"
    return " ".join([prefix, subcommand, *(str(a) for a in args if str(a))])


def cli_migrate_remedy() -> str:
    """Return the schema migration command hint for the current execution surface."""
    surface = os.environ.get(EXECUTION_SURFACE_KEY, "").strip()
    if surface == "cb-manuscript-dev-app":
        return "./cb-manuscript dev update"
    if surface == "cb-manuscript-app":
        return "./cb-manuscript update"
    return "uv run claire migrate"


def _preflight_time_notes(settings: Any) -> list[str]:
    """Report lines about the time zone and the log file (TIME_AND_LOG_UNIFICATION_DESIGN Sections 3.1 and 3.8). These are notes, not start blockers."""
    lines: list[str] = []
    sources: list[str] = []
    tz_env = os.environ.get("TZ")
    if tz_env is not None and tz_env != "UTC":
        sources.append(f"process environment TZ={tz_env}")
    env_file = Settings.model_config.get("env_file")
    if isinstance(env_file, (str, Path)) and Path(env_file).is_file():
        from dotenv import dotenv_values

        tz_file = dotenv_values(env_file).get("TZ")
        if tz_file is not None and tz_file != "UTC":
            sources.append(f"{env_file}: TZ={tz_file}")
    if sources:
        lines.append(f"time zone         : NOTE ({'; '.join(sources)})")
        lines.append('  -> Each container runs in UTC (Compose sets TZ: "UTC"). The TZ line of the env file has no effect. You can remove it.')
    if settings.log_dir is None:
        lines.append("log directory     : NOTE (CLAIRE_LOG_DIR is not set)")
        lines.append("  -> This process writes no log file. It writes log lines only to standard error.")
    else:
        lines.append(f"log directory     : {settings.log_dir}")
    return lines


def cmd_preflight(_args) -> int:
    s = get_settings()
    print("claire preflight")
    print("=" * 40)
    print(f"python            : {sys.version.split()[0]}")
    print(f"github repository : {s.effective_github_repository}")
    print(f"source base url   : {s.effective_source_base_url}")
    print(f"provider (config) : {s.provider}")
    print(f"provider (eff*)   : {s.effective_provider}")
    gemini_state = "yes" if s.gemini_api_key else "NO (-> mock)"
    print(f"  gemini key set  : {gemini_state}")
    print(f"telegram token    : {'set' if s.telegram_bot_token else 'NOT set'}")
    print(f"allowed users     : {sorted(s.allowed_user_ids) or 'ALL'}")
    print(f"db path           : {s.db_file}")
    print("vector backend cfg: brute")
    print(f"data lifecycle    : {s.data_lifecycle} (purge_allowed={'YES' if s.is_purge_allowed else 'NO'})")
    kb_visibility = "(db not initialized)"
    if s.db_file.is_file():
        conn = dbm.connect_existing(s.db_file, readonly=True)
        try:
            row = conn.execute("SELECT COALESCE(SUM(CASE WHEN is_public = 1 THEN 1 ELSE 0 END), 0), COALESCE(SUM(CASE WHEN is_public = 0 THEN 1 ELSE 0 END), 0) FROM knowledge_bases").fetchone()
            if row is not None:
                kb_visibility = f"{int(row[0])} public, {int(row[1])} private"
        except Exception:
            kb_visibility = "(unavailable)"
        finally:
            conn.close()
    print(f"kb visibility     : {kb_visibility}")
    print(f"server languages  : {', '.join(s.effective_preferred_languages)} (server default language; set it on /admin/server)")
    for line in _preflight_time_notes(s):
        print(line)

    ok, detail = probe_sqlite_vec()
    print(f"sqlite-vec probe  : {'OK' if ok else 'fallback->brute'} ({detail})")

    # provider 실호출 점검 (생성 + 임베딩이 조용히 실패하지 않는지)
    if s.effective_provider == "gemini":
        from .extract.provider import get_provider

        try:
            prov = get_provider(s)
            v = prov.embed("claire embedding probe")
            print(f"gemini embed      : OK (model={s.gemini_embed_model}, dim={len(v)})")
        except Exception as e:  # noqa: BLE001
            print(f"gemini embed      : FAIL ({type(e).__name__}: {str(e)[:120]})")
            print("  -> Semantic entity resolution is off. Examine the name of the embedding model.")
    else:
        print(f"provider          : {s.effective_provider} (no embed probe)")

    # DB 점검 (생성/초기화)
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    c = dbm.counts(conn)
    print(f"db counts         : {c}")
    conn.close()
    print("=" * 40)
    print("preflight: OK")
    return 0


def get_effective_settings(args: Any, doc_target: str | None = None, *, strict_kb_match: bool = False) -> tuple[Any, Any | None]:
    s = _with_current_runtime_config(get_settings())
    kb_ref = getattr(args, "kb", None)
    theme_ref = getattr(args, "theme", None)
    if kb_ref is not None and theme_ref is not None:
        raise ValueError("Cannot specify both --kb and --theme/-t")
    effective_ref = kb_ref if kb_ref is not None else theme_ref
    if effective_ref is not None:
        from .store.knowledge_base import get_kb_manager

        tm = get_kb_manager(s)
        try:
            theme = tm.resolve_cli_kb(effective_ref, allow_partial_label=not strict_kb_match)
        except Exception as exc:
            # Never fall back to the default KB when an explicit KB reference fails (PRINCIPLES C1).
            raise ValueError(f"Theme '{effective_ref}' is not found: {exc}") from exc
        return tm.get_settings_for_kb(theme.id, s), theme

    raw_target = doc_target or getattr(args, "target", None) or getattr(args, "doc_id", None) or getattr(args, "token", None)
    if raw_target and isinstance(raw_target, str) and raw_target.strip():
        from .store.knowledge_base import get_kb_manager

        tm = get_kb_manager(s)
        try:
            matches = tm.resolve_document_targets(target=raw_target.strip())
            if matches:
                matched_tid = matches[0].get("kb_id")
                if matched_tid is not None:
                    theme = tm.get_kb(matched_tid)
                    return tm.get_settings_for_kb(theme.id, s), theme
        except Exception:
            pass

    return s, None


def cmd_doctor(args) -> int:
    """지식그래프 및 DB 무결성 진단 및 자동 수복."""
    s, theme = get_effective_settings(args)
    if theme:
        print(f"[Theme to examine: #{theme.id} - {theme.label}]")
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    try:
        do_heal = getattr(args, "heal", False) or getattr(args, "apply", False)
        if do_heal:
            print("claire doctor: Broken reference cleanup of the knowledge graph starts...", flush=True)
            healed = dbm.heal_graph(conn, progress_callback=lambda msg: print(f"  {msg}", flush=True))
            print("=" * 50)
            print(f"• Dangling relations removed      : {healed['dangling_relations_removed']}")
            print(f"• Entity source references cleaned: {healed['stale_entity_sources_cleaned']}")
            print(f"• Relation source references cleaned: {healed['stale_relation_sources_cleaned']}")
            print(f"• Orphan or ghost entities removed: {healed['ghost_entities_pruned']}")
            print(f"• Orphan embeddings removed       : {healed['orphan_embeddings_removed']}")
            print(f"• FTS index rebuilt               : {healed['fts_reindexed']}")
            print("=" * 50)
            print("doctor: Broken reference cleanup is complete.")
            return 0

        report = dbm.diagnose_graph(conn)
        if getattr(args, "json", False):
            import json

            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0 if report["is_healthy"] else 1

        print("claire doctor: Integrity report of the knowledge graph and the database")
        from .core.ports import get_slide_renderer

        asc_exec = get_slide_renderer().find_asciidoctor_executable()
        asc_desc = " · ".join(asc_exec) if asc_exec else "not installed (asciidoctor-revealjs is necessary)"
        print(f"• Presentation compiler      : {asc_desc}")
        print("=" * 50)
        print(f"• Documents                  : {report['total_documents']}")
        print(f"• Entities                   : {report['total_entities']}")
        print(f"• Relations                  : {report['total_relations']}")
        print("-" * 50)
        print(
            f"• Dangling relations         : {report['dangling_relations_count']}"
            + (" [!]" if report["dangling_relations_count"] else " [✓]")
        )
        print(
            f"• Entity sources not valid   : {report['stale_entity_sources_count']}"
            + (" [!]" if report["stale_entity_sources_count"] else " [✓]")
        )
        print(
            f"• Relation sources not valid : {report['stale_relation_sources_count']}"
            + (" [!]" if report["stale_relation_sources_count"] else " [✓]")
        )
        print(
            f"• Orphan or ghost entities   : {report['ghost_entities_count']}"
            + (" [!]" if report["ghost_entities_count"] else " [✓]")
        )
        print(
            f"• Orphan embeddings          : {report['orphan_embeddings_count']}"
            + (" [!]" if report["orphan_embeddings_count"] else " [✓]")
        )
        print(f"• Entities without embedding : {report['missing_embeddings_count']}")
        print(f"• FTS index                  : {'[!] not in sync' if report['fts_desync'] else '[✓] in sync'}")
        if report.get("purged_tombstones_count"):
            print(f"• Purge tombstones           : {report['purged_tombstones_count']}")
        if report.get("tombstone_violations_count"):
            print(
                f"• Tombstone violations (documents that came back): {report['tombstone_violations_count']} [!] (run {cli_surface_command('purge')} again)"
            )
        if report["corrupted_summaries_count"]:
            print(
                f"• Summaries with AsciiDoc marks: {report['corrupted_summaries_count']} [!] ({cli_surface_command('regenerate')} can make them again)"
            )
        print("=" * 50)

        if report["is_healthy"]:
            print("doctor: OK (the knowledge graph and the database have no integrity problem)")
            return 0
        else:
            print("[!] Claire found integrity problems in the graph.")
            print("    To clean up the broken references, run this command:")
            print(f"    {cli_surface_command('doctor', '--heal')} (or {cli_surface_command('doctor', '--apply')})")
            return 0
    finally:
        conn.close()


def cmd_purge(args) -> int:
    """오염된 레거시 문서를 툼스톤 등록과 함께 원자적으로 연쇄 소각."""
    if getattr(args, "untombstone", False):
        return cmd_untombstone(args)
    s, theme = get_effective_settings(args)
    if not s.is_purge_allowed:
        print("claire purge: [error] The policy blocks the purge of data.", file=sys.stderr)
        print("The data lifecycle of this environment (CLAIRE_DATA_LIFECYCLE) is 'append-only'.", file=sys.stderr)
        print("To permit the purge of polluted data, set this value in the .env file:", file=sys.stderr)
        print("  CLAIRE_DATA_LIFECYCLE=purgeable", file=sys.stderr)
        print("  (or CLAIRE_ALLOW_PURGE=1)", file=sys.stderr)
        return 1

    if theme and not getattr(args, "json", False):
        print(f"[Theme to purge: #{theme.id} - {theme.label}]")
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    try:
        # 대상 문서 식별 (스마트 타깃 리졸버)
        target = getattr(args, "target", None)
        doc_id = getattr(args, "doc_id", None)
        url = getattr(args, "url", None)
        pattern = getattr(args, "pattern", None)
        canonical_url = getattr(args, "canonical_url", None)
        token = getattr(args, "token", None)

        matched_targets = dbm.resolve_document_targets(
            conn,
            target=target,
            doc_id=doc_id,
            url=url,
            canonical_url=canonical_url,
            token=token,
            pattern=pattern,
        )
        target_ids = [t["id"] for t in matched_targets]

        if not target_ids:
            query_hint = target or doc_id or url or canonical_url or pattern or "(no input)"
            print(f"claire purge: No document to purge agrees with the input '{query_hint}'.", file=sys.stderr)
            recent_docs = conn.execute(
                "SELECT id, title, url, canonical_url FROM documents ORDER BY fetched_at DESC LIMIT 5"
            ).fetchall()
            if recent_docs:
                print("\n[note] Documents that Claire collected recently:", file=sys.stderr)
                for rd in recent_docs:
                    u = rd["url"] or rd["canonical_url"] or "no-url"
                    print(f"  • [{rd['id'][:12]}] {rd['title'] or '(no title)'} ({u})", file=sys.stderr)
            print(f"\nTo find a document, use `{cli_surface_command('search', '<query>')}` or `{cli_surface_command('status')}`.", file=sys.stderr)
            return 0

        apply = getattr(args, "apply", False)
        reason = getattr(args, "reason", "manual_purge") or "manual_purge"
        no_tombstone = getattr(args, "no_tombstone", False)
        tombstone = not no_tombstone

        has_share_token = any(t.get("is_from_share_token") for t in matched_targets)

        if not apply:
            report = dbm.purge_document_cascade(
                conn, data_dir=s.data_dir, target_ids=target_ids, reason=reason, dry_run=True, tombstone=tombstone
            )
            if getattr(args, "json", False):
                import json

                report["targets_info"] = matched_targets
                print(json.dumps(report, ensure_ascii=False, indent=2))
                return 0

            print("claire purge: [Dry-Run] Report of the purge targets (nothing is deleted)")
            print("=" * 60)
            if has_share_token:
                print(" [⚠️  caution] The list has a document that a share link (?s=token) identifies.")
                print("      This operation does not only cancel the share. It purges the document, its graph nodes, and all its disk files permanently.")
                print("-" * 60)
            print(f"• Documents to purge        : {report['purged_count']}")
            print(f"• Tombstones                : {'not recorded (--no-tombstone, a new ingest is permitted)' if no_tombstone else 'recorded (a new ingest is blocked permanently)'}")
            print(f"• Disk files to delete      : {report['disk_files_count']}")
            print("-" * 60)
            print("Documents:")
            for d in report["target_documents"]:
                m_info = next((t for t in matched_targets if t["id"] == d["id"]), {})
                by_str = f" [matched by: {m_info.get('matched_by', 'direct')}]" if m_info else ""
                print(f"  - [{d['id']}] {d.get('title') or '(no title)'}{by_str}")
                if d.get("url"):
                    print(f"      Source URL: {d['url']}")
                if d.get("canonical_url") and d.get("canonical_url") != d.get("url"):
                    print(f"      Canonical URL: {d['canonical_url']}")
            print("=" * 60)
            print("[note] To purge the documents and compact the database (VACUUM), add the option --apply:")
            purge_args = ["--apply"]
            if no_tombstone:
                purge_args.append("--no-tombstone")
            purge_args.extend(f"'{did}'" for did in target_ids)
            print(f"  {cli_surface_command('purge', *purge_args)}")
            return 0

        confirmed = getattr(args, "yes", False)
        if not confirmed:
            if sys.stdin.isatty():
                try:
                    answer = input(f"\nPurge the {len(target_ids)} documents above permanently? [y/N]: ").strip().lower()
                except (EOFError, KeyboardInterrupt):
                    print("\nThe purge is cancelled.")
                    return 0
                if answer not in ("y", "yes"):
                    print("The purge is cancelled.")
                    return 0
            else:
                purge_args = ["--apply", "--yes"]
                if no_tombstone:
                    purge_args.append("--no-tombstone")
                purge_args.extend(f"'{did}'" for did in target_ids)
                print("\nIn a non-interactive environment, add the option --yes (-y):")
                print(f"  {cli_surface_command('purge', *purge_args)}")
                return 2

        # 실행
        print("claire purge: [purge starts] Atomic cascade purge and cleanup of the knowledge graph...", flush=True)
        report = dbm.purge_document_cascade(
            conn,
            data_dir=s.data_dir,
            target_ids=target_ids,
            reason=reason,
            dry_run=False,
            tombstone=tombstone,
            progress_callback=lambda msg: print(f"  {msg}", flush=True),
        )
        if getattr(args, "json", False):
            import json

            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0

        print("=" * 60)
        print(f"• Documents purged (DB)     : {report['deleted_documents']}")
        if no_tombstone:
            print(f"• Tombstones recorded       : 0 (--no-tombstone, a new ingest is permitted)")
        else:
            print(f"• Tombstones recorded       : {report['purged_count']}")
        print(f"• L1 inbox records deleted  : {report.get('deleted_raw_inbox', 0)}")
        print(f"• L2 disk files deleted     : {report['disk_files_unlinked']}")
        gh = report.get("graph_healed", {})
        print(f"• Entity sources cleaned    : {gh.get('stale_entity_sources_cleaned', 0)}")
        print(f"• Orphan entities purged    : {gh.get('ghost_entities_pruned', 0)}")
        print(f"• Dangling relations purged : {gh.get('dangling_relations_removed', 0)}")
        print(f"• Orphan embeddings purged  : {gh.get('orphan_embeddings_removed', 0)}")
        print(f"• FTS rebuilt               : {gh.get('fts_reindexed', 0)}")
        print(f"• DB VACUUM (space recovered): {'done' if report.get('vacuum_executed') else 'skipped or failed'}")
        print("=" * 60)
        print("[✓] Claire purged the polluted data from all of the system.")
        return 0
    finally:
        conn.close()


def cmd_untombstone(args) -> int:
    """등록된 툼스톤을 해제하여 재수집 및 재적재를 가능하게 복원."""
    s = get_settings()
    theme_ref = getattr(args, "theme", None)

    from .store.knowledge_base import get_kb_manager

    tm = get_kb_manager(s)
    target_themes: list[tuple[Any, Any | None]] = []
    if theme_ref is not None:
        try:
            t = tm.get_kb(theme_ref, label_match="partial")
        except KeyError as exc:
            raise ValueError(f"Theme '{theme_ref}' is not found: {exc}") from exc
        target_themes.append((tm.get_settings_for_kb(t.id, s), t))
    else:
        for t in tm.list_kbs():
            target_themes.append((tm.get_settings_for_kb(t.id, s), t))

    target = getattr(args, "target", None)
    doc_id = getattr(args, "doc_id", None)
    url = getattr(args, "url", None)
    canonical_url = getattr(args, "canonical_url", None)
    pattern = getattr(args, "pattern", None)

    total_removed = 0
    all_removed: list[dict[str, Any]] = []
    total_reset_inbox = 0

    for ts, theme in target_themes:
        conn = dbm.connect(ts.db_file)
        dbm.init_db(conn)
        try:
            res = dbm.remove_tombstones(
                conn,
                target=target,
                doc_id=doc_id,
                url=url,
                canonical_url=canonical_url,
                pattern=pattern,
            )
            if res["removed_count"] > 0:
                for item in res["removed_tombstones"]:
                    if theme:
                        item["kb_id"] = theme.id
                        item["theme_label"] = theme.label
                    all_removed.append(item)
                total_removed += res["removed_count"]
                total_reset_inbox += res["reset_inbox_count"]
        finally:
            conn.close()

    if getattr(args, "json", False):
        import json

        data = {
            "removed_count": total_removed,
            "removed_tombstones": all_removed,
            "reset_inbox_count": total_reset_inbox,
        }
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0 if total_removed > 0 else 1

    print("claire untombstone: Report of the tombstone removal")
    print("=" * 60)
    if total_removed == 0:
        query_hint = target or doc_id or url or canonical_url or pattern or "(no input)"
        print(f"[!] No tombstone agrees with: '{query_hint}'", file=sys.stderr)
        return 1

    print(f"• Tombstones removed       : {total_removed}")
    for t in all_removed:
        u = t.get("url") or t.get("canonical_url") or "no-url"
        theme_str = f" [{t['theme_label']}]" if "theme_label" in t else ""
        print(f"  - [{t['id']}]{theme_str} {u} (reason: {t.get('reason', 'unknown')})")
    if total_reset_inbox > 0:
        print(f"• Inbox (raw_inbox) reset  : {total_reset_inbox} (status -> pending, waits for a new collection)")
    print("=" * 60)
    print("[✓] The tombstones are removed. You can ingest the documents again.")
    return 0


def cmd_audit(args) -> int:
    """통합 시스템 감사(Audit): 지식그래프 무결성, 오염 잔재, 원문 절단, STT 상태 전수 점검 및 자동 수복."""
    import json
    s, theme = get_effective_settings(args)
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)

    check = getattr(args, "check", None) or "all"
    pattern = getattr(args, "target", None) or getattr(args, "pattern", None)
    do_heal = getattr(args, "heal", False) or getattr(args, "apply", False)

    try:
        # 1. 지식그래프 무결성 검사 및 자동 수복
        if check in ("graph", "integrity"):
            if do_heal:
                print("claire audit: Broken reference cleanup of the knowledge graph starts...", flush=True)
                healed = dbm.heal_graph(conn, progress_callback=lambda msg: print(f"  {msg}", flush=True))
                if getattr(args, "json", False):
                    print(json.dumps({"status": "healed", "details": healed}, ensure_ascii=False, indent=2))
                    return 0
                print("=" * 50)
                print(f"• Dangling relations removed      : {healed['dangling_relations_removed']}")
                print(f"• Entity source references cleaned: {healed['stale_entity_sources_cleaned']}")
                print(f"• Relation source references cleaned: {healed['stale_relation_sources_cleaned']}")
                print(f"• Orphan or ghost entities removed: {healed['ghost_entities_pruned']}")
                print(f"• Orphan embeddings removed       : {healed['orphan_embeddings_removed']}")
                print(f"• FTS index rebuilt               : {healed['fts_reindexed']}")
                print("=" * 50)
                print("audit: Broken reference cleanup is complete.")
                return 0

            report = dbm.diagnose_graph(conn)
            if getattr(args, "json", False):
                print(json.dumps(report, ensure_ascii=False, indent=2))
                return 0 if report["is_healthy"] else 1

            print("claire audit: Integrity report of the knowledge graph")
            print("=" * 50)
            print(f"• Documents                  : {report['total_documents']}")
            print(f"• Entities                   : {report['total_entities']}")
            print(f"• Relations                  : {report['total_relations']}")
            print("-" * 50)
            print(f"• Dangling relations         : {report['dangling_relations_count']}")
            print(f"• Orphan entities            : {report['orphan_entities_count']}")
            print(f"• Entities without embedding : {report['missing_embeddings_count']}")
            print(f"• FTS index                  : {'[!] not in sync' if report['fts_desync'] else '[✓] in sync'}")
            print("=" * 50)
            if report["is_healthy"]:
                print("audit: OK (the knowledge graph has no integrity problem)")
                return 0
            else:
                print("[!] Claire found integrity problems in the graph. The option --heal cleans up the broken references.")
                return 1

        # 2. 오염 잔재 및 툼스톤 감사
        elif check in ("residuals", "tombstone"):
            report = dbm.audit_residuals(conn, data_dir=s.data_dir, pattern_or_id=pattern)
            if getattr(args, "json", False):
                print(json.dumps(report, ensure_ascii=False, indent=2))
                return 0 if report["clean"] else 1

            print("claire audit: Audit of pollution residue and tombstones")
            print("=" * 60)
            if pattern:
                print(f"• Pattern or keyword        : '{pattern}'")
                print(f"• Documents that remain     : {report['matching_documents_count']}" + (" [!]" if report["matching_documents_count"] else " [✓] 0"))
                print(f"• L1 inbox records that remain: {report['matching_inbox_count']}" + (" [!]" if report["matching_inbox_count"] else " [✓] 0"))
                print(f"• L2 disk artifacts that remain: {report['matching_disk_artifacts_count']}" + (" [!]" if report["matching_disk_artifacts_count"] else " [✓] 0"))
                print(f"• Entity source references  : {report['matching_entity_sources_count']}" + (" [!]" if report["matching_entity_sources_count"] else " [✓] 0"))
                print(f"• Relation source references: {report['matching_relation_sources_count']}" + (" [!]" if report["matching_relation_sources_count"] else " [✓] 0"))
                print("-" * 60)
            print(f"• Tombstones                : {report['purged_tombstones_count']}")
            print(f"• Tombstone violations      : {report['tombstone_violations_count']}" + (" [!]" if report["tombstone_violations_count"] else " [✓] 0"))
            reclaim_kb = report["reclaimable_bytes"] / 1024
            print(f"• DB freelist (free space)  : {report['freelist_pages']} pages ({reclaim_kb:.1f} KB)")
            print("=" * 60)
            if report["clean"]:
                print("[✓] Clean: Claire found no residue of polluted data.")
                return 0
            else:
                print("[!] Warning: Claire found pollution residue or tombstone violations.")
                return 1

        # 3. 종합 전체 감사 (ALL)
        else:
            graph_rep = dbm.diagnose_graph(conn)
            resid_rep = dbm.audit_residuals(conn, data_dir=s.data_dir, pattern_or_id=pattern)
            is_clean = bool(graph_rep["is_healthy"] and resid_rep["clean"])

            combined = {
                "clean": is_clean,
                "graph_healthy": graph_rep["is_healthy"],
                "residuals_clean": resid_rep["clean"],
                "graph": graph_rep,
                "residuals": resid_rep,
            }
            if getattr(args, "json", False):
                print(json.dumps(combined, ensure_ascii=False, indent=2))
                return 0 if is_clean else 1

            print("claire audit: [all] Full audit of the knowledge graph and the system")
            print("=" * 60)
            print(f"• Knowledge graph integrity: {'[✓] correct' if graph_rep['is_healthy'] else '[!] defects found (--check graph --heal cleans them up)'}")
            print(f"• Pollution and tombstones: {'[✓] clean' if resid_rep['clean'] else '[!] pollution residue found'}")
            print(f"• Tombstones              : {resid_rep['purged_tombstones_count']}")
            print(f"• Documents / entities    : {graph_rep['total_documents']} / {graph_rep['total_entities']}")
            print("=" * 60)
            return 0 if is_clean else 1

    finally:
        conn.close()


def cmd_artifact_migrate(args) -> int:
    """마이그레이션: 레거시 gzip(.txt.gz) 아티팩트를 zstandard(.txt.zst)로 변환."""
    import json
    from .store.raw import migrate_artifacts

    s = get_settings()
    apply = getattr(args, "apply", False) and not getattr(args, "dry_run", False)
    level = getattr(args, "level", 3)
    stop_on_error = getattr(args, "stop_on_error", False)
    as_json = getattr(args, "json", False)

    result = migrate_artifacts(
        data_dir=s.data_dir,
        apply=apply,
        level=level,
        stop_on_error=stop_on_error,
    )

    if as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 1 if result["errors"] > 0 else 0

    mode_str = "APPLY (real conversion)" if apply else "DRY-RUN (simulation)"
    print(f"=== Artifact Compression Migration ({mode_str}) ===")
    print(f"  Artifacts in scope:   {result['total']}")
    print(f"  Converted or to convert: {result['migrated']}")
    print(f"  Already zstd:         {result['already_zst']}")
    print(f"  Conversion errors:    {result['errors']}")
    if result["bytes_before"] > 0:
        kb_before = result["bytes_before"] / 1024
        kb_after = result["bytes_after"] / 1024
        print(f"  Size change:          {kb_before:.1f} KB -> {kb_after:.1f} KB")
        print(f"  Savings:              {result['savings_pct']}%")

    if result["errors"] > 0:
        print(f"\n[errors ({result['errors']})]")
        for err in result.get("error_details", [])[:10]:
            print(f"  - doc_id={err.get('doc_id')}: {err.get('error')}")
        return 1

    if not apply and result["migrated"] > 0:
        print("\nTo apply the conversion, run the command again with the option --apply.")

    return 0


def cmd_media(args) -> int:
    """Migration of the local media into the object storage (FEDERATION_REMOTE_READING_DESIGN.md Section 9.3, unit FP4-1).

    The target is the object storage of the admin settings (with any mode). Without ``--apply`` the command changes nothing. ``--delete-source`` deletes the local files only after all files passed, and only when a media host is set: without a media host the app route ``/image`` reads the disk only (RT4).
    """
    import asyncio
    import json
    import sqlite3

    from .store import db as dbm
    from .store import media_storage
    from .store.secrets import SecretError

    s = get_settings()
    apply = bool(getattr(args, "apply", False)) and not getattr(args, "dry_run", False)
    delete_source = bool(getattr(args, "delete_source", False))
    if delete_source and not apply:
        print("media migrate: --delete-source needs --apply", file=sys.stderr)
        return 2
    if delete_source and not (getattr(s, "media_fqdn", "") or "").strip():
        print("media migrate: --delete-source is refused, because no media host is set (CLAIRE_MEDIA_FQDN). Without a media host, the images are read from the local disk only.", file=sys.stderr)
        return 2
    try:
        config = media_storage.target_config(s)
    except (sqlite3.Error, RuntimeError, SecretError, ValueError, KeyError) as e:
        print(f"media migrate: cannot read the object storage settings: {e}", file=sys.stderr)
        return 1
    if config is None:
        print("media migrate: the object storage settings are not complete. Set them in /admin/storage.", file=sys.stderr)
        return 1
    result = asyncio.run(media_storage.migrate_to_object_storage(s.data_dir, media_storage.build_s3_store(config), apply=apply, delete_source=delete_source))
    result["bucket"] = config.bucket
    if apply and s.db_file.is_file():
        try:
            conn = dbm.connect_existing(s.db_file)
            try:
                media_storage.record_migration_result(conn, result)
            finally:
                conn.close()
        except sqlite3.Error as e:
            print(f"media migrate: the result was not recorded for the console: {e}", file=sys.stderr)
    if getattr(args, "json", False):
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 1 if result["errors"] else 0
    mode_str = "APPLY" if apply else "DRY-RUN (no change)"
    print(f"=== Media migration to object storage ({mode_str}) ===")
    print(f"  Bucket:                {config.bucket}")
    print(f"  Local files in scope:  {result['total']}")
    print(f"  Already in the bucket: {result['already_stored']}")
    if apply:
        print(f"  Uploaded:              {result['uploaded']}")
        print(f"  Local files deleted:   {result['deleted_sources']}")
    else:
        print(f"  To upload:             {result['to_upload']}")
    print(f"  Errors:                {result['errors']}")
    if result["errors"]:
        print(f"\n[errors ({result['errors']})]")
        for err in result["error_details"][:10]:
            print(f"  - key={err.get('key')}: {err.get('error')}")
        return 1
    if not apply and result["to_upload"]:
        print("\nTo copy the files, run the command again with the option --apply.")
    return 0


def cmd_themes(args) -> int:
    """``claire theme``: the themes (collections of knowledge bases with one subject): list, run the judgement, and adjust (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Sections 8.2, 8.3, 13.4)."""
    import json

    from .collaboration import theme_judgement
    from .core import ids
    from .store import themes as themes_store
    from .store.knowledge_base import KnowledgeBaseNotFound, get_kb_manager

    s = get_settings()
    action = getattr(args, "themes_action", None) or "list"
    conn = dbm.connect(s.db_file)
    try:
        def _theme(reference: str):
            try:
                theme = themes_store.get_theme_by_number(conn, ids.parse_public_id(str(reference)))
            except ValueError:
                theme = None
            if theme is None:
                print(f"[error] No theme has the number {reference}.", file=sys.stderr)
            return theme

        if action == "list":
            rows = []
            for theme in themes_store.list_themes(conn, include_merged=True):
                members = themes_store.theme_members(conn, int(theme["id"]))
                rows.append({"number": ids.format_public_id(int(theme["number"])), "label": theme["label"], "knowledge_type": theme["knowledge_type"], "state": theme["state"], "label_locked": bool(theme["label_locked"]), "knowledge_bases": len(members)})
            if getattr(args, "json", False):
                print(json.dumps({"themes": rows}, ensure_ascii=False, indent=2))
            elif not rows:
                print(f"There are no themes. Run: {cli_surface_command('theme', 'judge')}")
            else:
                for row in rows:
                    print(f"{row['number']}  {row['knowledge_type']:<9} {row['state']:<7} {row['knowledge_bases']:>3} knowledge bases  {row['label']}")
            return 0
        if action == "judge":
            report = theme_judgement.run_judgement(conn)
            conn.commit()
            print(f"The judgement is complete: {report.signatures} signatures, {report.themes_active} active themes ({report.themes_new} new), {report.memberships} memberships.")
            return 0
        theme = _theme(args.theme)
        if theme is None:
            return 1
        if action == "rename":
            label = str(args.label or "").strip()
            if not label:
                print("[error] The label is empty.", file=sys.stderr)
                return 1
            themes_store.update_theme(conn, int(theme["id"]), label=label, label_locked=1)
            conn.commit()
            print(f"Theme {args.theme} has the label '{label}'. The judgement does not change this label.")
            return 0
        if action == "unlock":
            themes_store.update_theme(conn, int(theme["id"]), label_locked=0)
            conn.commit()
            print(f"The next judgement sets the label of theme {args.theme}.")
            return 0
        if action == "merge":
            target = _theme(args.into)
            if target is None:
                return 1
            try:
                themes_store.merge_themes(conn, source_id=int(theme["id"]), target_id=int(target["id"]))
            except ValueError as exc:
                print(f"[error] The merge is not possible: {exc}", file=sys.stderr)
                return 1
            conn.commit()
            print(f"Theme {args.theme} is merged into theme {args.into}.")
            return 0
        # pin, exclude, free: the membership of one knowledge base
        try:
            kb = get_kb_manager(s).get_kb_by_reference(args.kb)
        except KnowledgeBaseNotFound:
            print(f"[error] No knowledge base has the reference {args.kb}.", file=sys.stderr)
            return 1
        if theme["state"] == "merged":
            print("[error] A merged theme has no members.", file=sys.stderr)
            return 1
        if action == "pin" and not themes_store.fits_theme(conn, kb.id, theme["knowledge_type"]):
            # A personal knowledge base has no knowledge type and fits a theme of each type (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 10).
            print("[error] The knowledge type of the knowledge base is not the knowledge type of the theme.", file=sys.stderr)
            return 1
        themes_store.set_admin_member(conn, theme_id=int(theme["id"]), kb_id=kb.id, pinned=action == "pin", excluded=action == "exclude")
        if action == "pin":
            themes_store.update_theme(conn, int(theme["id"]), state="active")
        conn.commit()
        print({"pin": "The knowledge base is pinned to the theme.", "exclude": "The knowledge base is excluded from the theme.", "free": "The judgement decides the membership of the knowledge base again."}[action])
        return 0
    finally:
        conn.close()


# Messages for the codes of ``contributions.ContributionError`` (CLI text: ASD-STE100 English).
_CONTRIBUTE_ERRORS = {
    "document_not_found": "The document is not in the personal knowledge base.",
    "documents_invalid": "The list of documents is not valid. Give each document one time and obey the limit of documents for one submission.",
    "document_not_extracted": "The extraction of the document is not complete.",
    "contribution_duplicate": "The shared knowledge base has this document already.",
    "contribution_tombstoned": "The shared knowledge base removed this document before. It does not take the document again.",
    "contribution_approved": "The contribution is approved. You cannot withdraw it.",
    "contribution_closed": "The contribution is closed.",
    "contribution_not_found": "The admin account has no contribution with this number.",
    "pending_limit": "Too many contributions wait for a decision in this shared knowledge base.",
}


def cmd_contribute(args) -> int:
    """``claire contribute``: the contributions of the admin account to shared knowledge bases and themes, its reputation, its automatic rule, and the flag "never contribute" (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Sections 8.6, 9.1, 9.2, 9.9)."""
    import json

    from .collaboration import auto_contribution, contributions, reputation
    from .core import ids
    from .ingest.service import run_waiting_merge_jobs
    from .store import kb_collab
    from .store import themes as themes_store
    from .store.knowledge_base import KnowledgeBaseNotFound, get_kb_manager

    s = get_settings()
    action = args.contribute_action
    as_json = getattr(args, "json", False)
    account_id = dbm.ADMIN_ACCOUNT_ID
    manager = get_kb_manager(s)

    def _fail(message: str) -> int:
        print(f"[error] {message}", file=sys.stderr)
        return 1

    def _refused(exc: contributions.ContributionError) -> int:
        detail = "".join(f" ({key}: {value})" for key, value in exc.extra.items())
        return _fail(f"{_CONTRIBUTE_ERRORS.get(exc.code, exc.code)}{detail}")

    def _out(data: dict) -> None:
        print(json.dumps(data, ensure_ascii=False, indent=2))

    try:
        personal = manager.personal_kb_for(account_id)
    except KnowledgeBaseNotFound:
        return _fail("The admin account has no personal knowledge base.")
    conn = dbm.connect(s.db_file)
    try:
        def _kb_ref(kb_id: int) -> dict:
            try:
                kb = manager.get_kb(int(kb_id))
            except KnowledgeBaseNotFound:
                return {"knowledge_base": None, "label": None}
            return {"knowledge_base": ids.format_public_id(kb.number) if kb.number is not None else None, "label": kb.label}

        def _title(document_id) -> str | None:
            row = conn.execute("SELECT title FROM documents WHERE id=?", (document_id,)).fetchone()
            return None if row is None else row[0]

        def _active_theme(reference: str):
            try:
                theme = themes_store.get_theme_by_number(conn, ids.parse_public_id(str(reference)))
            except ValueError:
                theme = None
            if theme is None or theme["state"] != "active":
                print(f"[error] No active theme has the number {reference}.", file=sys.stderr)
                return None
            return theme

        def _own_document(document_id: str) -> bool:
            if conn.execute("SELECT 1 FROM documents WHERE id=? AND kb_id=?", (document_id, personal.id)).fetchone() is None:
                print(f"[error] The personal knowledge base has no document with the ID {document_id}.", file=sys.stderr)
                return False
            return True

        def _contribution_view(row: dict) -> dict:
            return {
                **_kb_ref(int(row["kb_id"])),
                "number": ids.format_public_id(int(row["public_id"])),
                "document": row["document_id"],
                "source_document": row["source_document_id"],
                "title": _title(row["document_id"]) or _title(row["source_document_id"]),
                "origin": row["origin"],
                "state": row["state"],
                "approved": row["approved_at"] is not None,
                "contributed_at": row["contributed_at"],
            }

        if action == "submit":
            theme_id = None
            if args.theme is not None:
                theme = _active_theme(args.theme)
                if theme is None:
                    return 1
                theme_id = int(theme["id"])
            try:
                number = contributions.submit_to_themes(conn, account_id=account_id, is_admin=True, personal_kb_id=personal.id, documents=[str(d).strip() for d in args.documents], theme_id=theme_id, origin=contributions.canonical_origin(s))
            except contributions.ContributionError as exc:
                conn.rollback()
                return _refused(exc)
            conn.commit()
            # The contribution of a reviewer needs no approval: its merge job runs now, with the provider of the server.
            run_waiting_merge_jobs(s)
            items = []
            for item in kb_collab.submission_items(conn, number):
                item_theme = themes_store.get_theme(conn, int(item["theme_id"])) if item["theme_id"] is not None else None
                made = {int(c["kb_id"]): c for c in kb_collab.contributions_of_item(conn, int(item["id"]))}
                reasons = {int(entry["kb_id"]): entry["reason"] for entry in item["skipped"]}
                targets = []
                for kb_id in item["target_kb_ids"]:
                    target = _kb_ref(kb_id)
                    if kb_id in made:
                        target.update({"state": made[kb_id]["state"], "contribution": ids.format_public_id(int(made[kb_id]["public_id"])), "approved": made[kb_id]["approved_at"] is not None})
                    else:
                        target.update({"state": "skipped", "reason": reasons.get(kb_id)})
                    targets.append(target)
                view = {
                    "document": item["source_document_id"],
                    "title": _title(item["source_document_id"]),
                    "theme": None if item_theme is None else ids.format_public_id(int(item_theme["number"])),
                    "theme_label": None if item_theme is None else item_theme["label"],
                    "routed_by": item["routed_by"],
                    "score": item["match_score"],
                    "targets": targets,
                }
                if item_theme is None:
                    view["code"] = "no_theme"
                items.append(view)
            if as_json:
                _out({"ok": True, "submission": {"number": ids.format_public_id(number), "items": items}})
                return 0
            print(f"Submission {ids.format_public_id(number)}:")
            for view in items:
                print(f"{view['document']}  {view['title'] or ''}")
                if view.get("code") == "no_theme":
                    print(f"  no_theme: No theme matches this document. Give a theme with the option --theme, or contribute directly: {cli_surface_command('contribute', 'direct', '<kb>', '<document>')}")
                    continue
                score = "" if view["score"] is None else f", score {view['score']:.2f}"
                print(f"  theme {view['theme']} ({view['theme_label']}), selected by the {view['routed_by']}{score}")
                if not view["targets"]:
                    print("  The theme has no active shared knowledge base that takes the document.")
                for target in view["targets"]:
                    if target["state"] == "skipped":
                        print(f"  {target['knowledge_base']}  {target['label']}: skipped ({target['reason']})")
                    else:
                        print(f"  {target['knowledge_base']}  {target['label']}: {target['state']}, contribution {target['contribution']}{', approved' if target['approved'] else ', not approved'}")
            return 0

        if action == "direct":
            try:
                kb = manager.get_kb_by_reference(args.kb)
            except KnowledgeBaseNotFound:
                kb = None
            if kb is None or not kb.is_shared:
                return _fail(f"No shared knowledge base has the number {args.kb}.")
            if kb.state != "active":
                return _fail("The shared knowledge base is archived. It is read-only.")
            membership = kb_collab.get_membership(conn, kb.id, account_id)
            is_reviewer = membership is not None and membership["state"] == "active" and membership["role"] in ("collaborator", "moderator")
            try:
                approved, pending = contributions.direct_mode(conn, kb_id=kb.id, account_id=account_id, is_reviewer=is_reviewer, is_admin=True)
                row = contributions.contribute_direct(conn, kb_id=kb.id, source_kb_id=personal.id, source_document_id=str(args.document).strip(), contributor_account_id=account_id, approved=approved, pending=pending)
            except contributions.ContributionError as exc:
                conn.rollback()
                return _refused(exc)
            conn.commit()
            run_waiting_merge_jobs(s)
            view = _contribution_view(kb_collab.get_contribution(conn, int(row["public_id"])) or row)
            if as_json:
                _out({"ok": True, "contribution": view})
            else:
                print(f"Contribution {view['number']} to the shared knowledge base {view['knowledge_base']} ({view['label']}): {view['state']}{', approved' if view['approved'] else ', not approved'}.")
            return 0

        if action == "list":
            views = [_contribution_view(row) for row in kb_collab.contributions_of_account(conn, account_id, origin=args.origin)]
            if as_json:
                _out({"contributions": views})
            elif not views:
                print("The admin account has no contributions.")
            else:
                for view in views:
                    print(f"{view['number']}  {view['state']:<8} {view['origin']:<8} {'approved' if view['approved'] else 'open':<8} {view['knowledge_base']} ({view['label']})  {view['source_document'] or '-'}  {view['title'] or ''}")
            return 0

        if action == "withdraw":
            try:
                number = ids.parse_public_id(str(args.contribution))
            except ValueError:
                number = None
            row = kb_collab.get_contribution(conn, number) if number is not None else None
            if row is None or row["contributor_account_id"] != account_id:
                return _fail(f"The admin account has no contribution with the number {args.contribution}.")
            try:
                contributions.withdraw(conn, Path(s.data_dir), kb_id=int(row["kb_id"]), contribution=number, account_id=account_id)
            except contributions.ContributionError as exc:
                return _refused(exc)
            print(f"Contribution {args.contribution} is withdrawn. Its copy is deleted from the shared knowledge base.")
            return 0

        if action == "reputation":
            current = reputation.refresh(conn, account_id)
            conn.commit()
            settings = reputation.read_settings(conn)
            limits = {"pending": reputation.pending_limit(settings, current.level), "auto_documents": reputation.auto_contribution_limit(settings, current.level)}
            if as_json:
                _out({**current.to_dict(), "limits": limits})
                return 0
            rate = "no value (too few decisions)" if current.approval_rate is None else f"{current.approval_rate:.2f}"
            auto_limit = {None: "no limit", 0: "paused"}.get(limits["auto_documents"], f"{limits['auto_documents']} documents for each run and target")
            print(f"Level:                  {current.level}")
            print(f"Approval rate:          {rate} ({current.decisions} decisions)")
            print(f"Pending limit:          {limits['pending']} contributions in one shared knowledge base")
            print(f"Automatic contribution: {auto_limit}")
            return 0

        if action == "rule":
            from .store.knowledge_base import allowed_seed_kb_ids, resolve_seed_entities

            def _rule_view(rule: dict | None) -> dict | None:
                if rule is None:
                    return None
                rule_themes = [themes_store.get_theme(conn, theme_id) for theme_id in rule["theme_ids"]]
                excluded_kbs = []
                for kid in rule.get("excluded_kb_ids") or ():
                    try:
                        kb = manager.get_kb(int(kid))
                    except Exception:
                        continue
                    if kb.is_shared and kb.number is not None:
                        excluded_kbs.append({"number": ids.format_public_id(kb.number), "label": kb.label})
                return {
                    "state": rule["state"],
                    "include_uploads": bool(rule["include_uploads"]),
                    "seed_entities": list(rule.get("seed_entities") or ()),
                    "excluded_kbs": excluded_kbs,
                    "memberships": bool(rule["to_memberships"]),
                    "mutual": bool(rule["to_mutual"]),
                    "themes": [{"number": ids.format_public_id(int(t["number"])), "label": t["label"]} for t in rule_themes if t is not None],
                    "activated_at": rule.get("activated_at"),
                }

            def _print_rule(view: dict | None, switch: bool) -> None:
                print(f"Remote federated auto-contribution switch: {'on' if switch else 'off'}")
                if view is None:
                    print("The admin account has no automatic rule.")
                    return
                print(f"State:       {view['state']}")
                print(f"Seeds:       " + (", ".join(f"{s_item['type']}:{s_item['name']}" for s_item in view["seed_entities"]) or "none"))
                print(f"Excluded:    " + (", ".join(f"{k['number']} ({k['label']})" for k in view["excluded_kbs"]) or "none"))
                print(f"Uploads:     {'on' if view['include_uploads'] else 'off'}")
                print(f"Memberships: {'on' if view['memberships'] else 'off'}")
                print(f"Mutual:      {'on' if view['mutual'] else 'off'}")
                print("Themes:      " + (", ".join(f"{t['number']} ({t['label']})" for t in view["themes"]) or "none"))

            switch = auto_contribution.switch_on(conn)
            if args.rule_action == "show":
                view = _rule_view(kb_collab.get_auto_rule(conn, account_id))
                if as_json:
                    _out({"server_switch": switch, "rule": view})
                else:
                    _print_rule(view, switch)
                return 0
            # set
            raw_seeds = []
            for spec in args.seed or []:
                if ":" not in spec:
                    return _fail(f"invalid seed specification {spec!r}; expected TYPE:NAME")
                etype, ename = spec.split(":", 1)
                raw_seeds.append({"type": etype.strip(), "name": ename.strip()})
            try:
                pool = allowed_seed_kb_ids(conn, account_id=account_id, personal_only=True)
                resolved_seeds = list(resolve_seed_entities(conn, raw_seeds, allowed_kb_ids=pool))
            except ValueError as exc:
                return _fail(str(exc))
            excluded_kb_ids: list[int] = []
            for ref in args.exclude or []:
                try:
                    ex_kb = manager.get_kb_by_reference(ref)
                except Exception:
                    return _fail(f"shared knowledge base not found: {ref}")
                if not ex_kb.is_shared:
                    return _fail(f"shared knowledge base not found: {ref}")
                if ex_kb.id not in excluded_kb_ids:
                    excluded_kb_ids.append(ex_kb.id)
            theme_ids = []
            for reference in args.theme or []:
                theme = _active_theme(reference)
                if theme is None:
                    return 1
                theme_ids.append(int(theme["id"]))
            rule = {
                "state": args.state,
                "to_memberships": args.memberships == "on",
                "to_mutual": args.mutual == "on",
                "include_uploads": args.uploads == "on",
                "theme_ids": sorted(set(theme_ids)),
                "seed_entities": resolved_seeds,
                "excluded_kb_ids": excluded_kb_ids,
            }
            # The dry run (design Section 9.9 rule 6): the documents that the rule sends now to each target. A paused rule sends nothing.
            # A target on another server (federation design Section 12.3) has the address of its actor and its server in place of the number of a knowledge base of this server.
            from .collaboration.contributions import canonical_origin

            origin = canonical_origin(s)
            targets = [
                ({"knowledge_base": None, "label": t["label"], "remote": True, "server": t["server"], "actor": t["kb_iri"], "mode": t["mode"], "documents": t["documents"]} if "remote_id" in t else {**_kb_ref(t["kb_id"]), "remote": False, "mode": t["mode"], "documents": t["documents"]})
                for t in auto_contribution.plan(conn, account_id, rule, origin=origin)
            ] if rule["state"] == "active" else []
            made = None
            if args.apply:
                kb_collab.save_auto_rule(conn, account_id=account_id, **rule)
                conn.commit()
                made = auto_contribution.run_account(conn, account_id, origin=origin)
                if made:
                    run_waiting_merge_jobs(s)
            view = _rule_view(kb_collab.get_auto_rule(conn, account_id)) if args.apply else _rule_view(rule)
            if as_json:
                data = {"ok": True, "applied": bool(args.apply), "server_switch": switch, "rule": view, "targets": targets}
                if made is not None:
                    data["contributions"] = made
                _out(data)
                return 0
            if rule["state"] == "active":
                count = sum(len(t["documents"]) for t in targets)
                print(f"Dry run: the rule sends {count} documents to {len(targets)} shared knowledge bases now.")
                for target in targets:
                    where = f"{target['actor']}  {target['label']} [{target['server']}]" if target["remote"] else f"{target['knowledge_base']}  {target['label']}"
                    print(f"  {where} ({target['mode']}): {len(target['documents'])} documents")
                    for doc in target["documents"]:
                        print(f"    {doc['document']}  score {doc['score']:.2f}  {doc['title'] or ''}")
            if not args.apply:
                print("No change was made. To set the rule, run the command again with the option --apply.")
                return 0
            _print_rule(view, switch)
            print(f"The rule is set. The run made {made} contributions.")
            return 0

        if action == "blocks":
            documents = sorted(kb_collab.contribution_blocks(conn, account_id))
            if as_json:
                _out({"documents": documents})
            elif not documents:
                print("No document has the flag \"never contribute\".")
            else:
                for document_id in documents:
                    print(f"{document_id}  {_title(document_id) or ''}")
            return 0

        # block, unblock: the flag "never contribute" of one document of the personal knowledge base
        document_id = str(args.document).strip()
        if not _own_document(document_id):
            return 1
        kb_collab.set_contribution_block(conn, account_id=account_id, document_id=document_id, blocked=action == "block")
        conn.commit()
        if as_json:
            _out({"ok": True, "document": document_id, "blocked": action == "block"})
        elif action == "block":
            print(f"Document {document_id} has the flag \"never contribute\". The automatic rule does not send it.")
        else:
            print(f"Document {document_id} does not have the flag \"never contribute\".")
        return 0
    finally:
        conn.close()


def cmd_theme(args) -> int:
    """테마(다중 DB 격리) 조회, 정의, 수정, 삭제."""
    import json
    from .store.queries import theme_summary
    from .store.knowledge_base import get_kb_manager

    s = get_settings()
    tm = get_kb_manager(s)
    action = getattr(args, "theme_action", None) or "list"

    if action == "list":
        tm.reload()
        themes = tm.list_kbs()
        as_json = getattr(args, "json", False)
        out = []
        for t in themes:
            t_settings = tm.get_settings_for_kb(t.id)
            stats = {"documents": 0, "entities": 0, "relations": 0}
            if t_settings.db_file.is_file():
                try:
                    conn = dbm.connect_existing(t_settings.db_file, readonly=True)
                    try:
                        stats = theme_summary(conn, include_hidden=True)
                    finally:
                        conn.close()
                except Exception:
                    pass
            d = t.to_dict()
            d["stats"] = stats
            out.append(d)

        if as_json:
            print(json.dumps({"themes": out}, ensure_ascii=False, indent=2))
            return 0

        print(f"Claire Bible themes ({len(out)} in total)")
        print("=" * 78)
        print(f"{'ID':<4} {'Label':<18} {'Docs/Entities/Rels':<16} {'Public':<8} {'Slides':<6} {'Default'}")
        print("-" * 78)
        for d in out:
            st = f"{d['stats']['documents']} / {d['stats']['entities']} / {d['stats']['relations']}"
            is_def = "★ default" if d["is_personal"] else ""
            pub_st = "public" if d.get("is_public", True) else "private 🔒"
            pres_st = "ON 📊" if d.get("presentation_enabled", False) else "OFF"
            print(f"{d['id']:<4} {d['label']:<18} {st:<16} {pub_st:<8} {pres_st:<6} {is_def}")
            if d.get("description"):
                print(f"     - Description: {d['description']}")
            print(f"     ㄴ DB  : {d['db_path']}")
        print("=" * 78)
        return 0

    elif action == "define":
        label = str(getattr(args, "label", "") or "").strip()
        if not label:
            print("[error] Give the theme name with the option --label.", file=sys.stderr)
            return 1
        desc = str(getattr(args, "desc", "") or getattr(args, "description", "") or "").strip()
        is_public = getattr(args, "is_public", True)
        if is_public is None:
            is_public = True
        pres_enabled = bool(getattr(args, "presentation_enabled", False))
        if pres_enabled:
            msg = "Presentations are temporarily sealed for redesign."
            if getattr(args, "json", False):
                print(json.dumps({"status": "error", "error": msg}, ensure_ascii=False))
            else:
                print(f"[error] {msg}", file=sys.stderr)
            return 4
        try:
            theme = tm.define_kb(
                label,
                description=desc,
                is_public=is_public,
                presentation_enabled=pres_enabled,
                knowledge_type=getattr(args, "knowledge_type", None),
            )
            if getattr(args, "json", False):
                print(json.dumps({"ok": True, "theme": theme.to_dict()}, ensure_ascii=False, indent=2))
            else:
                print(f"[done] Theme #{theme.id} is made.")
                print(f"  • ID         : {theme.id}")
                print(f"  • Label        : {theme.label}")
                print(f"  • Visibility   : {'Public' if theme.is_public else 'Private 🔒'}")
                print(f"  • Presentation : {'ON 📊' if theme.presentation_enabled else 'OFF 🚫'}")
                print(f"  • Description  : {theme.description or '(none)'}")
                print(f"  • SQLite path  : {theme.db_path}")
            return 0
        except Exception as exc:
            print(f"[error] Claire cannot make the theme: {exc}", file=sys.stderr)
            return 1

    elif action == "update":
        kb_id = getattr(args, "id", None)
        if kb_id is None:
            print("[error] Give the ID of the theme to change.", file=sys.stderr)
            return 1
        label = getattr(args, "label", None)
        desc = getattr(args, "desc", None) or getattr(args, "description", None)
        is_public = getattr(args, "is_public", None)
        pres_enabled = getattr(args, "presentation_enabled", None)
        if pres_enabled is True:
            msg = "Presentations are temporarily sealed for redesign."
            if getattr(args, "json", False):
                print(json.dumps({"status": "error", "error": msg}, ensure_ascii=False))
            else:
                print(f"[error] {msg}", file=sys.stderr)
            return 4
        try:
            theme = tm.update_kb(
                kb_id,
                label=label,
                description=desc,
                is_public=is_public,
                presentation_enabled=pres_enabled,
            )
            if getattr(args, "json", False):
                print(json.dumps({"ok": True, "theme": theme.to_dict()}, ensure_ascii=False, indent=2))
            else:
                print(f"[done] The metadata of theme #{theme.id} is changed.")
                print(f"  • Label        : {theme.label}")
                print(f"  • Visibility   : {'Public' if theme.is_public else 'Private 🔒'}")
                print(f"  • Presentation : {'ON 📊' if theme.presentation_enabled else 'OFF 🚫'}")
                print(f"  • Description  : {theme.description or '(none)'}")
                print(f"  (The directory path does not change: {theme.db_path})")
            return 0
        except Exception as exc:
            print(f"[error] Claire cannot change the theme: {exc}", file=sys.stderr)
            return 1

    elif action in ("delete", "reset"):
        kb_id = getattr(args, "id", None)
        if kb_id is None:
            verb = "delete" if action == "delete" else "reset"
            print(f"[error] Give the ID of the theme to {verb}.", file=sys.stderr)
            return 1
        try:
            target_theme = tm.get_kb(kb_id, label_match="partial")
        except Exception as exc:
            print(f"[error] The theme is not found: {exc}", file=sys.stderr)
            return 1

        if action == "delete":
            if target_theme.is_personal or target_theme.id == 0:
                print(f"[error] You cannot delete the default theme (ID {target_theme.id}).", file=sys.stderr)
                return 1

        purge = action == "delete" and getattr(args, "purge", False)
        removes_data = action == "reset" or purge
        counts = tm.kb_data_counts(target_theme.id) if removes_data else None

        if not getattr(args, "apply", False):
            plan = {
                "dry_run": True,
                "action": action,
                "theme": target_theme.to_dict(),
                "purge": purge,
                "data_to_delete": counts,
            }
            if getattr(args, "json", False):
                print(json.dumps({"ok": True, "plan": plan}, ensure_ascii=False, indent=2))
            else:
                verb = "delete" if action == "delete" else "reset"
                print(f"[Dry-Run] Plan to {verb} theme #{target_theme.id} [{target_theme.label}] (no change)")
                if action == "delete":
                    print("  • Remove from the registry: yes")
                    print(f"  • Purge the data permanently: {'yes' if purge else 'no (--purge is not given)'}")
                else:
                    print(f"  • Theme ID / path kept   : #{target_theme.id} (/themes/{target_theme.number}/)")
                if counts is not None:
                    print(f"  • Documents to purge     : {counts['documents']}")
                    print(f"  • Entities to purge      : {counts['entities']}")
                    print(f"  • Relations to purge     : {counts['relations']}")
                print(f"  {cli_surface_command('kb', action, str(kb_id), '--apply')}")
            return 0

        if removes_data and not getattr(args, "yes", False):
            if not sys.stdin.isatty():
                print(
                    f"\n[error] In a non-interactive environment, add the option --yes (-y):\n  {cli_surface_command('kb', action, str(kb_id), '--apply', '--yes')}",
                    file=sys.stderr,
                )
                return 2
            try:
                if action == "delete":
                    prompt = f"[warning] Delete theme #{target_theme.id} [{target_theme.label}] and purge its data permanently? (y/N): "
                else:
                    prompt = (
                        f"[warning] Reset all documents, knowledge nodes, and relations of theme #{target_theme.id} [{target_theme.label}]?\n"
                        f"      The theme ID and its path (/themes/{target_theme.number}/) stay. (y/N): "
                    )
                confirm = input(prompt)
                if confirm.strip().lower() not in ("y", "yes"):
                    print("The operation is cancelled.")
                    return 0
            except (EOFError, KeyboardInterrupt):
                print("\nThe operation is cancelled.")
                return 0

        if action == "delete":
            try:
                theme = tm.delete_kb(target_theme.id, purge=purge)
                if getattr(args, "json", False):
                    print(json.dumps({"ok": True, "deleted": theme.to_dict()}, ensure_ascii=False, indent=2))
                else:
                    print(f"[done] Theme #{theme.id} [{theme.label}] is deleted. (data purged: {'yes' if purge else 'no'})")
                return 0
            except Exception as exc:
                print(f"[error] Claire cannot delete the theme: {exc}", file=sys.stderr)
                return 1

        try:
            stats = tm.reset_kb(target_theme.id)
            if getattr(args, "json", False):
                print(json.dumps({"ok": True, "reset": stats}, ensure_ascii=False, indent=2))
            else:
                print(f"[done] All data of theme #{stats['kb_id']} [{stats['theme_label']}] is reset.")
                print(f"  • Theme ID           : #{stats['kb_id']} (kept)")
                print(f"  • Documents purged  : {stats['deleted_documents']}")
                print(f"  • Entities purged   : {stats['deleted_entities']}")
                print(f"  • Relations purged  : {stats['deleted_relations']}")
                print("  (The knowledge graph and the documents are fully reset. You can start a new ingest.)")
            return 0
        except Exception as exc:
            print(f"[error] Claire cannot reset the theme: {exc}", file=sys.stderr)
            return 1

    else:
        print(f"[error] Unknown action: {action}", file=sys.stderr)
        return 1


def cmd_stats(args) -> int:
    s, theme = get_effective_settings(args)
    if theme:
        print(f"[Theme: #{theme.id} - {theme.label}]")
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    c = dbm.counts(conn)
    for k, v in c.items():
        print(f"{k:12s}: {v}")
    conn.close()
    return 0


def cmd_status(_args) -> int:
    """현황 한눈에: 운영(설정/벡터/모델) · DB(그래프 규모/소스/타입) · 진행(inbox/연결)."""
    from .ops.status import build_status_text

    print(build_status_text(get_settings(), full=True))
    return 0


def cmd_queue(args) -> int:
    """비동기 큐 (inbox / refresh / expand) 상태 및 대기/실패 항목 조회."""
    import json
    from .ops.status import build_queue_dashboard

    s = get_settings()
    action = getattr(args, "action", "status")
    queue_name = getattr(args, "queue_name", None) or getattr(args, "name", None)
    limit = getattr(args, "limit", 20) or 20

    if action == "list" and queue_name is None:
        print("claire queue list: Give the queue to show (inbox | refresh | expand).", file=sys.stderr)
        return 2

    if getattr(args, "json", False):
        conn = dbm.connect(s.db_file)
        dbm.init_db(conn)
        try:
            data = {
                "inbox": dbm.inbox_status_counts(conn),
                "refresh": dbm.refresh_status_counts(conn),
                "expand": dbm.expand_status_counts(conn),
            }
            print(json.dumps(data, ensure_ascii=False, indent=2))
            return 0
        finally:
            conn.close()

    print(build_queue_dashboard(s, queue_name=queue_name, limit=limit))
    return 0


def cmd_repo(_args) -> int:
    """소스 리포지토리 정보와 접근 URL 출력."""
    s = get_settings()
    print(f"Repository : {s.effective_github_repository}")
    print(f"Source URL : {s.effective_source_base_url}")
    return 0


def _set_plugin_process(name: str) -> None:
    """A long-running process writes data/run/plugins_<name>.json (docs/implementation/INGESTION.md §2.2)."""
    from .plugin_host.runtime import runtime

    runtime().set_process_name(name)
    from .store.provider_keys import set_process_label

    set_process_label(name)


def cmd_bot(_args) -> int:
    _set_plugin_process("bot")
    from .telegram.supervisor import run_bot

    return run_bot()


def cmd_serve_api(_args) -> int:
    _set_plugin_process("api")
    from .api.server import run_api

    return run_api()


def cmd_replay_failed(args) -> int:
    from .ingest.service import IngestService

    s = get_settings()
    svc = IngestService(s)
    include_permanent = bool(getattr(args, "include_failed", False))
    results = svc.replay_failed(limit=args.limit, include_permanent=include_permanent)
    if not results:
        print("No failed item to ingest again.")
        return 0
    ok = sum(1 for _, r in results if r.error is None and not r.duplicate)
    for inbox_id, r in results:
        status = "OK" if r.error is None else f"ERR:{r.error[:50]}"
        print(f"  inbox#{inbox_id}: {status}")
    print(f"Ingested again: {ok} of {len(results)} succeeded")
    return 0


def cmd_recover_run(args) -> int:
    """[자동복구] error inbox 중 재시도 도래분을 1회 재적재(게이팅·지수백오프)."""
    from .ingest.service import IngestService
    from .core.progress import track_batch_progress

    s = get_settings()
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    due_count = len(dbm.due_for_recovery(conn, max_attempts=args.max_attempts, limit=args.limit))
    conn.close()

    if due_count == 0:
        print("No item is due for a new ingest.")
        return 0

    svc = IngestService(s)
    try:
        with track_batch_progress("Automatic recovery of failed collections", due_count) as reporter:
            results = svc.recover_failed(
                max_attempts=args.max_attempts, base_delay=args.base_delay, limit=args.limit,
                reporter=reporter)
            reporter.print_summary()
    except KeyboardInterrupt:
        return 130

    for r in results:
        if r["status"] in ("done", "duplicate"):
            print(f"  ✅ inbox#{r['inbox_id']}: {r['status']}")
        elif r["status"] == "failed":
            print(f"  ⛔ inbox#{r['inbox_id']}: permanent failure {str(r.get('error',''))[:50]}")
        else:
            print(f"  ↻ inbox#{r['inbox_id']}: retry scheduled {str(r.get('error',''))[:50]}")
    ok = sum(1 for r in results if r["status"] in ("done", "duplicate"))
    print(f"Recovered {ok} of {len(results)}")
    return 0


def _alert_permanent_failures(failed_items: list[dict]) -> None:
    """영구실패 inbox 를 소유자에게 텔레그램으로 알림(미설정/실패해도 루프는 계속)."""
    from .ops.notify import notify_owner

    s = get_settings()
    lines = [f"⛔ claire automatic recovery: {len(failed_items)} permanent failures (retry limit reached)"]
    for r in failed_items[:5]:
        theme = f"theme#{r['_kb_id']} " if "_kb_id" in r else ""
        lines.append(f"• {theme}inbox#{r['inbox_id']}: {str(r.get('error', ''))[:100]}")
    if len(failed_items) > 5:
        lines.append(f"… and {len(failed_items) - 5} more")
    lines.append("Use `/failed` in Telegram to see the list, then `/retry <number>` to try again.")
    sent = notify_owner(s.telegram_bot_token, s.notify_chat_id, "\n".join(lines))
    print(f"[recover] Permanent failure notice {'sent' if sent else 'not sent (not configured or failed)'}",
          flush=True)


@dataclass
class _ThemeLoopState:
    """상주 큐 루프의 서비스 캐시와 다음 round-robin 시작점을 보존한다."""

    services: dict[int, tuple[tuple[str, str], Any]] = field(default_factory=dict)
    next_kb_id: int | None = None


def _close_theme_service(service: Any) -> None:
    """캐시에서 제거되는 서비스가 보유한 선택적 provider client를 정리한다."""
    for resource in (
        service,
        getattr(service, "provider", None),
        getattr(getattr(service, "provider", None), "client", None),
    ):
        close = getattr(resource, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001
                pass
            return


def _theme_provider_context(theme_settings: Any, theme: Any) -> tuple[Any, Any]:
    """테마 소유 계정의 (``ProviderContext``, 정책 예외). 소유 계정이 없으면 호스트 운영자(관리자) 컨텍스트다."""
    from .ingest.service import resolve_service_context

    try:
        return resolve_service_context(theme_settings, getattr(theme, "account_id", None))
    except Exception:  # noqa: BLE001 — 설정 대역(테스트) 등 컨텍스트를 만들 수 없는 경우는 서비스가 스스로 정한다
        return None, None


def _context_fingerprint(provider_context: Any, provider_error: Any) -> tuple:
    from .ingest.service import context_cache_key

    if provider_context is None:
        return ("unresolved",)
    return context_cache_key(provider_context, provider_error)


def _build_theme_service(
    service_factory: Callable[..., Any],
    theme_settings: Any,
    theme: Any,
    provider_context: Any,
    provider_error: Any,
) -> Any:
    """테마 서비스를 만든다. 계정 컨텍스트를 받는 팩토리(``IngestService``)에는 컨텍스트를 넘기고, 아니면 예전 서명으로 부른다."""
    account_id = getattr(theme, "account_id", None)
    attempts: list[dict[str, Any]] = []
    if provider_context is not None:
        attempts.append(
            {
                "kb_id": theme.id,
                "account_id": account_id,
                "provider_context": provider_context,
                "provider_error": provider_error,
            }
        )
    attempts += [{"kb_id": theme.id, "account_id": account_id}, {"kb_id": theme.id}]
    for kwargs in attempts:
        try:
            return service_factory(theme_settings, **kwargs)
        except TypeError:
            continue
    return service_factory(theme_settings)


def _theme_services_for_cycle(
    base_settings: Any,
    state: _ThemeLoopState,
    service_factory: Callable[[Any], Any],
) -> list[tuple[Any, Any]]:
    """매 cycle 레지스트리를 재조회하고 활성 테마 서비스를 순환 순서로 반환."""
    from .store.knowledge_base import KnowledgeBaseManager

    active = KnowledgeBaseManager(
        base_settings, writable=False
    ).active_kb_settings(base_settings)

    # CT10: watch, refresh, expand, and recover run only in personal knowledge bases. A shared knowledge base has no owner, so no worker takes its rows (the server provider must not pay for them).
    active = [(theme, theme_settings) for theme, theme_settings in active if not getattr(theme, "is_shared", False)]

    account_statuses: dict[int, str] | None = None
    db_file = getattr(base_settings, "db_file", None) or getattr(base_settings, "db_path", None)
    if db_file and Path(db_file).is_file():
        try:
            from .store import db as dbm
            conn = dbm.connect_existing(Path(db_file), readonly=True)
            try:
                rows = conn.execute("SELECT id, status FROM accounts").fetchall()
                account_statuses = {int(r[0]): str(r[1]) for r in rows}
            finally:
                conn.close()
        except Exception:
            account_statuses = None

    if account_statuses is not None:
        filtered_active = []
        for theme, theme_settings in active:
            account_id = getattr(theme, "account_id", None)
            if account_id is not None:
                status = account_statuses.get(account_id)
                # 정지(suspended), 삭제 중(deleting), 소각(purged) 계정 테마는 건너뜀 (설계 §10.2, §15 S8)
                if status in ("suspended", "deleting", "purged"):
                    continue
            filtered_active.append((theme, theme_settings))
        active = filtered_active

    active_ids = {theme.id for theme, _ in active}
    for removed_id in set(state.services) - active_ids:
        removed = state.services.pop(removed_id, None)
        if removed is not None:
            _close_theme_service(removed[1])

    ordered: list[tuple[Any, Any]] = []
    for theme, theme_settings in active:
        # 테마 소유 계정의 프로바이더 컨텍스트(설계 §10.2). 자격·출처·등급이 바뀌면 서비스를 새로 만든다.
        provider_context, provider_error = _theme_provider_context(theme_settings, theme)
        fingerprint = (
            str(getattr(theme_settings, "db_file", "")),
            str(getattr(theme_settings, "data_dir", "")),
            _context_fingerprint(provider_context, provider_error),
            _providers_fingerprint(theme_settings),
            _limits_fingerprint(theme_settings),
        )
        cached = state.services.get(theme.id)
        if cached is None or cached[0] != fingerprint:
            if cached is not None:
                _close_theme_service(cached[1])
            service = _build_theme_service(
                service_factory, theme_settings, theme, provider_context, provider_error
            )
            state.services[theme.id] = (fingerprint, service)
        else:
            service = cached[1]
        ordered.append((theme, service))

    if not ordered:
        return []
    ids = [theme.id for theme, _ in ordered]
    if state.next_kb_id in ids:
        start = ids.index(state.next_kb_id)
    else:
        start = 0
    rotated = ordered[start:] + ordered[:start]
    state.next_kb_id = ids[(start + 1) % len(ids)]
    return rotated


def _with_current_limits(settings: Any) -> Any:
    """Return the settings with the values of data/ingest_limits.json as they are now. A loop daemon calls this at each cycle, so a change in the WebUI applies without a restart of the daemon."""
    from .core.ingest_limit_manager import get_ingest_limit_manager

    limits = get_ingest_limit_manager(settings.data_dir).get_settings_dict()
    return settings.model_copy(update=limits)


def _with_current_providers(settings: Any) -> Any:
    """Return the settings with the current values of data/providers.json when present."""
    data_dir = getattr(settings, "data_dir", None)
    if not data_dir:
        return settings
    providers_path = Path(data_dir) / "providers.json"
    if not providers_path.is_file():
        return settings
    from .core.provider_manager import ProviderManager

    updates = ProviderManager(data_dir=data_dir, auto_migrate=False).get_settings_dict()
    return settings.model_copy(update=updates)


def _with_current_runtime_config(settings: Any) -> Any:
    """Return the settings with the current providers.json and ingest_limits.json values."""
    current = _with_current_providers(settings)
    data_dir = getattr(current, "data_dir", None)
    if data_dir and (Path(data_dir) / "ingest_limits.json").is_file():
        return _with_current_limits(current)
    return current


def _providers_fingerprint(theme_settings: Any) -> tuple:
    """Return a canonical fingerprint of provider settings for worker-loop service reuse."""
    routing = getattr(theme_settings, "feature_routing", None)
    canonical_routing = (
        tuple(
            (str(slot), tuple(sorted((str(k), str(v)) for k, v in spec.items())))
            for slot, spec in sorted(routing.items())
            if isinstance(spec, dict)
        )
        if isinstance(routing, dict)
        else ()
    )
    return (
        getattr(theme_settings, "provider", None),
        getattr(theme_settings, "gemini_model", None),
        getattr(theme_settings, "gemini_effort", None),
        getattr(theme_settings, "gemini_embed_model", None),
        getattr(theme_settings, "embed_task_type", None),
        canonical_routing,
        getattr(theme_settings, "enable_jev", None),
        getattr(theme_settings, "jev_model", None),
        getattr(theme_settings, "stt_model", None),
        getattr(theme_settings, "enable_video_transcription", None),
    )


def _limits_fingerprint(theme_settings: Any) -> tuple:
    """The limit values of the theme settings. When one changes, the loop makes the theme service again."""
    from .core.ingest_limit_manager import DEFAULT_INGEST_LIMITS_CONFIG

    return tuple((k, getattr(theme_settings, k, None)) for k in DEFAULT_INGEST_LIMITS_CONFIG["limits"])


def _loop_error_text(exc: BaseException) -> str:
    """루프 출력용 오류 문자열. 정책 예외는 ``code: …``, 비밀은 지운다(설계 §11.3)."""
    from .ingest.pipeline import error_text

    return error_text(exc)


def _run_queue_round_robin(
    services: list[tuple[Any, Any]],
    *,
    batch: int,
    operation: Callable[[Any], list[dict]],
) -> tuple[list[dict], list[dict]]:
    """테마마다 한 건씩 처리해 전체 batch 상한과 오류 격리를 보장한다."""
    remaining = max(0, int(batch))
    active = list(services)
    results: list[dict] = []
    errors: list[dict] = []
    while remaining > 0 and active:
        progressed = False
        next_active: list[tuple[Any, Any]] = []
        for theme, service in active:
            if remaining <= 0:
                break
            try:
                current = operation(service)
            except Exception as exc:  # noqa: BLE001
                errors.append(
                    {"kb_id": theme.id, "theme_label": theme.label, "error": _loop_error_text(exc)}
                )
                continue
            if not current:
                continue
            progressed = True
            for item in current:
                item["_kb_id"] = theme.id
                item["_theme_label"] = theme.label
            results.extend(current)
            remaining -= len(current)
            if remaining > 0:
                next_active.append((theme, service))
        if not progressed:
            break
        active = next_active
    return results, errors


def _run_recover_cycle(
    base_settings: Any,
    args: Any,
    state: _ThemeLoopState,
    service_factory: Callable[[Any], Any],
) -> dict:
    services = _theme_services_for_cycle(base_settings, state, service_factory)
    results, errors = _run_queue_round_robin(
        services,
        batch=args.batch,
        operation=lambda service: service.recover_failed(
            max_attempts=args.max_attempts,
            base_delay=args.base_delay,
            limit=1,
        ),
    )
    return {"results": results, "errors": errors, "themes": len(services)}


def cmd_recover_loop(args) -> int:
    """error inbox 를 interval 초마다 자동 재적재(전용 컨테이너용 데몬)."""
    _set_plugin_process("recover_loop")
    from .accounts.provider_policy import refuse_personal_keys_in_this_process

    refuse_personal_keys_in_this_process()
    import time

    from .ingest.service import IngestService

    from .ops.loop_runtime import start_loop

    s = get_settings()
    state = _ThemeLoopState()
    recorder = start_loop(s.data_dir, "recover", interval=args.interval)
    print(f"claire recover-loop starts (interval={args.interval}s, batch={args.batch}, "
          f"max_attempts={args.max_attempts}). Ctrl+C stops it.", flush=True)
    while True:
        try:
            s = _with_current_runtime_config(s)
            cycle = _run_recover_cycle(s, args, state, IngestService)
            results = cycle["results"]
            if results:
                ok = sum(1 for r in results if r["status"] in ("done", "duplicate"))
                failed_items = [r for r in results if r["status"] == "failed"]
                print(f"[recover] {len(results)} tried, {ok} recovered, permanent failures "
                      f"{len(failed_items)}", flush=True)
                # 영구실패(=재시도 상한 도달)는 사람이 봐야 하는 신호 → 소유자 DM 경보.
                if failed_items:
                    _alert_permanent_failures(failed_items)
            else:
                print("[recover] Nothing to ingest again; waiting", flush=True)
            for error in cycle["errors"]:
                print(
                    f"[recover] theme#{error['kb_id']} [{error['theme_label']}] error: "
                    f"{error['error']}",
                    flush=True,
                )
            recorder.cycle_ok({
                "tried": len(results),
                "recovered": sum(1 for r in results if r["status"] in ("done", "duplicate")),
                "permanent_failures": sum(1 for r in results if r["status"] == "failed"),
                "theme_errors": len(cycle["errors"]),
            })
        except Exception as e:  # noqa: BLE001
            print(f"[recover] Error: {_loop_error_text(e)}", flush=True)
            recorder.cycle_failed(_loop_error_text(e))
        time.sleep(max(60, args.interval))


def cmd_refresh_mark(args) -> int:
    """갱신 대상 문서를 큐에 등록(기본: 본문 빈약 문서)."""
    from .ingest.service import IngestService

    svc = IngestService(get_settings())
    n = svc.mark_thin_for_refresh(
        max_len=args.max_len, host=args.host, reason=args.reason,
        include_partial=args.include_partial)
    print(f"Queued {n} documents to refresh (max_len<{args.max_len}"
          + (f", host={args.host}" if args.host else "")
          + (", +partial" if args.include_partial else "")
          + f", reason={args.reason})")
    return 0


def cmd_refresh_run(args) -> int:
    """갱신 큐 1회 처리."""
    from .ingest.service import IngestService
    from .core.progress import track_batch_progress

    s = get_settings()
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    rows = dbm.pending_refresh(conn, limit=args.limit)
    conn.close()

    if not rows:
        print("No item waits for a refresh.")
        return 0

    svc = IngestService(s)
    try:
        with track_batch_progress("Document refresh queue", len(rows)) as reporter:
            results = svc.run_refresh_queue(limit=args.limit, reporter=reporter)
            reporter.print_summary()
    except KeyboardInterrupt:
        return 130

    for r in results:
        if r["status"] == "done":
            print(f"  ✅ {r['document_id']}: {r['old_len']}→{r['new_len']} chars "
                  f"(new {r.get('entities_created',0)} · linked {r.get('entities_linked',0)})")
        elif r["status"] == "nochange":
            print(f"  = {r['document_id']}: no change ({r['new_len']} chars)")
        else:
            print(f"  ❌ {r['document_id']}: {r.get('error','')[:60]}")
    done = sum(1 for r in results if r["status"] == "done")
    print(f"Refreshed {done} of {len(results)}")
    return 0


def _refresh_loop_alias_correction(settings: Any) -> None:
    """The alias correction step of the refresh loop, after the refresh batch. A failure prints a line and never stops the loop."""
    try:
        out = _scheduled_alias_correction_sweep(settings)
        if out is not None:
            _print_alias_correction_sweep(out, prefix="[refresh] ")
    except Exception as exc:  # noqa: BLE001 - the loop continues
        print(f"[refresh] Alias correction sweep error: {_loop_error_text(exc)}", flush=True)


def cmd_refresh_loop(args) -> int:
    """갱신 큐를 interval 초마다 자동 처리(전용 컨테이너용 데몬)."""
    _set_plugin_process("refresh_loop")
    from .accounts.provider_policy import refuse_personal_keys_in_this_process

    refuse_personal_keys_in_this_process()
    import time

    from .ingest.service import IngestService

    from .ops.loop_runtime import start_loop

    s = get_settings()
    state = _ThemeLoopState()
    recorder = start_loop(s.data_dir, "refresh", interval=args.interval)
    print(f"claire refresh-loop starts (interval={args.interval}s, batch={args.batch}). Ctrl+C stops it.", flush=True)
    while True:
        try:
            s = _with_current_runtime_config(s)
            cycle = _run_refresh_cycle(s, args, state, IngestService)
            due = cycle["enqueued"]
            if due:
                print(f"[refresh] Queued {due} watched pages for a new crawl", flush=True)
            results = cycle["results"]
            if results:
                done = sum(1 for r in results if r["status"] == "done")
                print(f"[refresh] {len(results)} processed, {done} refreshed", flush=True)
            else:
                # 큐가 비어도 살아있음을 알리는 heartbeat(로그 가시성 확보).
                print("[refresh] Queue is empty; waiting", flush=True)
            for error in cycle["errors"]:
                print(
                    f"[refresh] theme#{error['kb_id']} [{error['theme_label']}] "
                    f"{error['stage']} error: {error['error']}",
                    flush=True,
                )
            recorder.cycle_ok({
                "enqueued": due,
                "processed": len(results),
                "refreshed": sum(1 for r in results if r["status"] == "done"),
                "theme_errors": len(cycle["errors"]),
            })
        except Exception as e:  # noqa: BLE001
            print(f"[refresh] Error: {_loop_error_text(e)}", flush=True)
            recorder.cycle_failed(_loop_error_text(e))
        _refresh_loop_alias_correction(s)
        time.sleep(max(60, args.interval))


def _notify_expansion(results: list[dict]) -> None:
    """자동 확장으로 새 지식이 쌓였으면 소유자에게 텔레그램 알림(실패해도 루프 계속)."""
    from .ops.notify import notify_owner

    stored = [r for r in results if r.get("stored")]
    if not stored:
        return
    s = get_settings()
    total = sum(r["stored"] for r in stored)
    lines = [f"🔗 Link expansion: Claire followed {total} links and added them to the knowledge base."]
    for r in stored[:5]:
        kb_id = r.get("_kb_id")
        theme_label = str(r.get("_theme_label") or "").strip()
        if kb_id is not None:
            label = f" [{theme_label}]" if theme_label else ""
            lines.append(f"theme#{kb_id}{label}: {r['stored']} ingested")
        for f in r.get("followed", []):
            if f.get("stored"):
                lines.append(f"• {f.get('title') or f.get('url')}")
    sent = notify_owner(s.telegram_bot_token, s.notify_chat_id, "\n".join(lines[:12]))
    print(f"[expand] Ingest notice {'sent' if sent else 'not sent (not configured or failed)'}", flush=True)


def cmd_expand_run(args) -> int:
    """자동 확장 큐 1회 처리."""
    from .ingest.service import IngestService
    from .core.progress import track_batch_progress

    s = get_settings()
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    rows = dbm.pending_expand(conn, limit=args.limit)
    conn.close()

    if not rows:
        print("No item waits for expansion.")
        return 0

    svc = IngestService(s)
    try:
        with track_batch_progress("Link expansion queue", len(rows)) as reporter:
            results = svc.run_expand_queue(limit=args.limit, reporter=reporter)
            reporter.print_summary()
    except KeyboardInterrupt:
        return 130

    for r in results:
        if r.get("error"):
            print(f"  ❌ {r.get('document_id', '?')}: {str(r['error'])[:60]}")
        else:
            print(f"  🔗 {r.get('document_id', '?')}: candidates {r.get('candidates', 0)} · selected {r.get('selected', 0)}"
                  f" · ingested {r.get('stored', 0)} · shadow records {r.get('shadowed', 0)} · skipped {r.get('skipped', 0)}")
    print(f"{len(results)} processed, {sum(r.get('stored',0) for r in results)} ingested")
    return 0


def cmd_pair_review(args) -> int:
    import json as _json

    from .store import pair_review

    s, theme = get_effective_settings(args)
    kb_ids = [theme.id] if theme else None
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    try:
        if args.pair_action == "report":
            rep = pair_review.report(conn, kb_ids=kb_ids)
            if args.json:
                print(_json.dumps(rep, ensure_ascii=False, indent=2))
                return 0
            items, verdicts = rep["items"], rep["verdicts"]
            print(f"Entity pair review (rule {rep['rule_version']}): {items['total']} items, {items['with_consensus']} with a consensus "
                  f"({items['positives']} same), {items['with_prelabel']} with a pre-label.")
            print(f"  verdicts: {verdicts['total']} from {verdicts['accounts']} accounts ({verdicts['blind']} blind).")
            alias = rep["alias_collision"]
            if alias["total"]:
                print(f"  alias correction duplicate judgements (not in the numbers of Jev): {alias['total']} items, {alias['with_consensus']} with a consensus ({alias['positives']} same).")
            for model, data in rep["jev_by_model"].items():
                print(f"  Jev {model}: {data['labeled_pairs']} labeled pairs, {data['positives']} same, latency p95 {data['latency_ms_p95']} ms")
                for t, c in data["thresholds"].items():
                    print(f"    at {t}: TP {c['tp']} FP {c['fp']} FN {c['fn']} precision {c['precision']} (95% low {c['precision_low95']}) recall {c['recall']}")
            j = rep["judge"]
            print(f"  LLM judge: TP {j['tp']} FP {j['fp']} FN {j['fn']} precision {j['precision']} recall {j['recall']}")
            print(f"  pipeline merges: {rep['pipeline_merges']['labeled']} labeled, {rep['pipeline_merges']['false_merges']} false")
            print(f"  gate: {rep['gate']['positives_now']} of {rep['gate']['positives_needed_with_zero_errors']} positives that the gate needs.")
            return 0
        where, params = "", []
        if kb_ids:
            where, params = " WHERE kb_id=?", [kb_ids[0]]
        sql = "SELECT * FROM pair_review_items" + where + " ORDER BY created_at DESC, id DESC"
        if args.limit and args.limit > 0:
            sql += f" LIMIT {int(args.limit)}"
        rows = [dict(r) for r in conn.execute(sql, params)]
        counts = {int(r["id"]): pair_review.item_counts(conn, int(r["id"])) for r in rows}
    finally:
        conn.close()
    out = []
    for r in rows:
        c = counts[int(r["id"])]
        out.append({
            "id": r["id"], "kb_id": r["kb_id"], "document_id": r["document_id"], "reasons": _json.loads(r["reasons"]),
            "new_entity": _json.loads(r["new_entity"])["name"], "candidate": _json.loads(r["candidate"])["name"],
            "outcome": r["outcome"], "merged": bool(r["merged"]), "jev_noul": r["jev_noul"],
            "prelabel_status": r["prelabel_status"], "prelabel_noul": r["prelabel_noul"],
            "verdict_counts": c, "consensus": pair_review.consensus(c),
        })
    if args.json:
        print(_json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    print(f"Entity pair review: {len(out)} items.")
    for it in out:
        jev = "-" if it["jev_noul"] is None else f"{it['jev_noul']:.2f}"
        pre = "-" if it["prelabel_noul"] is None else f"{it['prelabel_noul']:.2f}"
        print(f"  #{it['id']} {it['new_entity']} | {it['candidate']}  [{', '.join(it['reasons'])}] outcome {it['outcome']} jev {jev} pre-label {pre} consensus {it['consensus'] or '-'} {it['verdict_counts']}")
    return 0


def _alias_correction_provider(settings: Any, conn: Any, kb_id: int) -> tuple[Any, Any]:
    """The vector store and the provider for an alias correction action, only when the knowledge base has a target embedding space (as the resolver). Else (None, None)."""
    from .extract.alias_correction import embedding_tools

    return embedding_tools(settings, conn, kb_id)


def _alias_correction_server_key() -> str:
    """The server Gemini key of the live settings (data/providers.json as it is now), read at use time. The alias correction uses it for all knowledge bases (ALIAS_CORRECTION_DESIGN.md D7)."""
    return str(getattr(_with_current_runtime_config(get_settings()), "gemini_api_key", "") or "")


def _print_alias_correction_sweep(out: dict[str, Any], prefix: str = "") -> None:
    proposals = ", ".join(f"{k} {v}" for k, v in out["proposals"].items()) or "none"
    print(f"{prefix}Alias correction sweep #{out['sweep_id']} (knowledge bases: {out['kb_scope']}): new cases {out['detected']}, stale cases {out['stale']}, requests {out['requests']}, input tokens {out['input_tokens']}, engine errors {out['errors']}, automatic corrections {out['auto_applied']}.", flush=True)
    print(f"{prefix}  proposals: {proposals}", flush=True)
    if out["duplicate_items"]:
        print(f"{prefix}  entity pair review items for duplicate judgements: {len(out['duplicate_items'])}", flush=True)
    if out.get("changed_meanwhile"):
        print(f"{prefix}  cases that a person decided during the sweep (the sweep kept their decision): {out['changed_meanwhile']}", flush=True)
    if out["auto_verify_failed"]:
        print(f"{prefix}  automatic corrections that the verify step rolled back: {out['auto_verify_failed']}", flush=True)
    if out["no_key"]:
        print(f"{prefix}  [warning] The server has no Gemini key. Each case to ask has the status engine_error:no_key. No request was sent.", flush=True)
    if out["circuit_open"]:
        print(f"{prefix}  [warning] The engine had errors in a row. The requests stop for some minutes. The other cases stay open for the next sweep.", flush=True)
    if out["limit_reached"]:
        print(f"{prefix}  The sweep stopped at the request limit. The other cases stay open for the next sweep.", flush=True)


def _print_alias_correction_report(rep: dict[str, Any]) -> None:
    print(f"Alias correction report (current model {rep['current_model']}).")
    for cls, data in rep["classes"].items():
        cap = data["run_cap"] if data["run_cap"] is not None else "not set"
        print(f"  action class {cls}: role {data['role']}, required streak {data['required_streak']}, run cap {cap}")
        for model, m in data["models"].items():
            print(f"    {model}: streak {m['streak']} of {m['required_streak']}; labels {m['labels']} (correct {m['correct']}, wrong {m['wrong']}); precision {m['precision']} (95% low {m['precision_low95']}); low bound of {m['required_streak']} correct labels {m['required_streak_low95']}")
    proposals = ", ".join(f"{k} {v}" for k, v in rep["proposals"].items()) or "none"
    print(f"  proposals: {proposals}; unsure {rep['unsure']}")
    for name, e in rep["engine"].items():
        status = ", ".join(f"{k} {v}" for k, v in e["status"].items())
        print(f"  engine {name}: requests {e['requests']}, input tokens {e['input_tokens']}; {status}")
    last = rep["last_sweep"]
    if last:
        print(f"  last sweep #{last['id']} ({last['trigger']}, knowledge bases {last['kb_scope']}): requests {last['requests']}, engine errors {last['errors']}, automatic corrections {last['auto_applied']}")
    else:
        print("  no sweep yet")


def _scheduled_alias_correction_sweep(settings: Any) -> dict[str, Any] | None:
    """Section 12.4 of ALIAS_CORRECTION_DESIGN.md: one sweep of all knowledge bases when ``sweep_enabled`` is on and the last sweep is older than ``sweep_interval_hours``. Return the sweep result, or None when no sweep is due. The caller catches each error."""
    from .extract import alias_correction_sweep as acs

    db_file = Path(settings.db_file)
    if not db_file.exists():
        return None
    # An existing database only: the hook does not make the file or change the journal mode in each cycle.
    conn = dbm.connect_existing(db_file)
    try:
        due, _reason = acs.sweep_due(conn)
        if not due:
            return None
        res = acs.run_sweep(
            conn, trigger="schedule", kb_ids=None, api_key=str(getattr(settings, "gemini_api_key", "") or ""),
            data_dir=getattr(settings, "data_dir", None), embedding_for=lambda kb_id: _alias_correction_provider(settings, conn, kb_id),
        )
        return res.to_dict()
    finally:
        conn.close()


def cmd_alias_correction(args) -> int:
    """``claire alias-correction``: Detect, the sweep, the report, the case list, and the manual actions of the alias correction (ALIAS_CORRECTION_DESIGN.md Section 12.3). Only ``sweep`` calls a model. The CLI acts as the administrator account."""
    import json as _json

    from .extract import alias_correction as ac
    from .extract.alias_correction_sweep import SweepRunning
    from .store import alias_correction as ac_store

    s, theme = get_effective_settings(args)
    action = args.ac_action
    as_json = bool(getattr(args, "json", False))
    actor_account = dbm.ADMIN_ACCOUNT_ID
    actor = f"account:{actor_account}"
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)

    def _fail(message: str) -> int:
        print(f"[error] {message}", file=sys.stderr)
        return 1

    def _names(ids: list[str], kb_id: int) -> list[str]:
        out = []
        for eid in ids:
            ent = dbm.get_entity(conn, eid, kb_id=kb_id)
            out.append(f"{ent.name} [{ent.type}] ({eid})" if ent is not None else f"(missing) ({eid})")
        return out

    try:
        if action == "scan":
            kb_ids = [int(theme.id)] if theme else [int(r[0]) for r in conn.execute("SELECT id FROM knowledge_bases ORDER BY id").fetchall()]
            report: list[dict[str, Any]] = []
            for kb_id in kb_ids:
                res = ac.detect(conn, kb_id, make_cases=bool(args.record))
                report.append({"kb_id": kb_id, "suspects": res.counts(), "cases_made": len(res.created), "skipped": res.skipped})
            if as_json:
                print(_json.dumps({"record": bool(args.record), "knowledge_bases": report}, ensure_ascii=False, indent=2))
                return 0
            print("Alias correction scan" + (" (new suspects are recorded as open cases)" if args.record else " (count only: no case is made)") + ". No model call. The graph does not change.")
            for r in report:
                c = r["suspects"]
                print(f"  knowledge base {r['kb_id']}: name_collision {c['name_collision']}, shared_alias {c['shared_alias']}, version_alias {c['version_alias']}; new cases {r['cases_made']}, skipped {r['skipped']}")
            return 0

        if action == "sweep":
            from .extract import alias_correction_sweep as acs

            if not args.all and theme is None:
                return _fail("Give -t KB or --all.")
            if args.limit is not None and args.limit < 1:
                return _fail("--limit must be 1 or more.")
            res = acs.run_sweep(
                conn, trigger="cli", kb_ids=None if args.all or theme is None else [int(theme.id)], api_key=_alias_correction_server_key(), limit=args.limit,
                data_dir=getattr(s, "data_dir", None), embedding_for=lambda kb_id: _alias_correction_provider(s, conn, kb_id),
            )
            if as_json:
                print(_json.dumps(res.to_dict(), ensure_ascii=False, indent=2))
                return 0
            _print_alias_correction_sweep(res.to_dict())
            return 0

        if action == "report":
            from .extract import alias_correction_sweep as acs

            rep = acs.report(conn)
            if as_json:
                print(_json.dumps(rep, ensure_ascii=False, indent=2))
                return 0
            _print_alias_correction_report(rep)
            return 0

        if action == "list":
            kb_ids = [int(theme.id)] if theme else None
            cases = ac_store.list_cases(conn, kb_ids=kb_ids, status=args.status, case_class=args.case_class, limit=args.limit)
            if as_json:
                print(_json.dumps(cases, ensure_ascii=False, indent=2))
                return 0
            print(f"Alias correction cases: {len(cases)}.")
            for c in cases:
                holder = _names([c["entity_id"]], c["kb_id"])[0]
                present = "" if c["alias_present"] else " (refused, not on the entity)"
                print(f"  #{c['id']} kb {c['kb_id']} {c['case_class']} {c['status']} proposal {c['proposal'] or '-'}: {c['alias']!r}{present} on {holder}; others {len(c['other_ids'])}")
            return 0

        if action == "show":
            case = ac_store.get_case(conn, args.case)
            if case is None:
                return _fail(f"Case {args.case} does not exist.")
            data = {
                **case,
                "holder": _names([case["entity_id"]], case["kb_id"])[0],
                "others": _names(case["other_ids"], case["kb_id"]),
                "actions": ac_store.actions_of_case(conn, case["id"]),
                "verdicts": ac_store.verdicts_of_case(conn, case["id"]),
                "queries": ac_store.queries_of_case(conn, case["id"]),
            }
            if as_json:
                print(_json.dumps(data, ensure_ascii=False, indent=2))
                return 0
            print(f"Case #{case['id']} (knowledge base {case['kb_id']}): {case['case_class']}, status {case['status']}, proposal {case['proposal'] or '-'}")
            print(f"  alias: {case['alias']!r}" + ("" if case["alias_present"] else " (refused at ingest, not on the entity)"))
            print(f"  holder: {data['holder']}")
            for name in data["others"]:
                print(f"  other: {name}")
            for a in data["actions"]:
                state = f"rolled back by {a['rolled_back_by']}" if a["rolled_back_at"] else "in effect"
                print(f"  action #{a['id']} {a['action']} by {a['actor']} ({state})")
            for v in data["verdicts"]:
                print(f"  verdict of account {v['account_id']}: {v['verdict']} {v['action'] or ''}")
            return 0

        if action == "apply":
            case = ac_store.get_case(conn, args.case)
            if case is None:
                return _fail(f"Case {args.case} does not exist.")
            vstore, provider = _alias_correction_provider(s, conn, int(case["kb_id"]))
            res = ac.apply_case(conn, args.case, action=args.action, target_entity_id=args.to, actor=actor, account_id=actor_account, vstore=vstore, provider=provider)
            out = {"case": res.case_id, "action_id": res.action_id, "action": res.action, "status": res.status, "embedding_synced": res.embedding_synced, "verify_problems": res.verify_problems}
            if as_json:
                print(_json.dumps(out, ensure_ascii=False, indent=2))
            elif res.status == "applied":
                print(f"Case #{res.case_id}: action #{res.action_id} {res.action} is applied.")
            else:
                print(f"Case #{res.case_id}: action #{res.action_id} {res.action} is rolled back, because the verify step found problems:")
                for p in res.verify_problems:
                    print(f"  {p}")
            if res.embedding_synced is False:
                print("[warning] The knowledge base has a target embedding space, but the embeddings are not written again.", file=sys.stderr)
            return 0 if res.status == "applied" else 1

        if action == "reject":
            ac.reject_case(conn, args.case, account_id=actor_account)
            print(_json.dumps({"case": args.case, "status": "rejected"}) if as_json else f"Case #{args.case} is rejected.")
            return 0

        if action == "rollback":
            row = ac_store.get_action(conn, args.action_id)
            if row is None:
                return _fail(f"Action {args.action_id} does not exist.")
            vstore, provider = _alias_correction_provider(s, conn, int(row["kb_id"]))
            rb = ac.rollback_action(conn, args.action_id, by=actor, vstore=vstore, provider=provider)
            out = {"action_id": rb.action_id, "restored": rb.restored, "reason": rb.reason, "kept_added": rb.kept_added, "embedding_synced": rb.embedding_synced}
            if as_json:
                print(_json.dumps(out, ensure_ascii=False, indent=2))
            else:
                if rb.reason == "no_source":
                    print(f"Action #{rb.action_id} is rolled back. The exclusion is removed. The alias is not added again, because no remaining source of the entity gave it.")
                else:
                    print(f"Action #{rb.action_id} is rolled back ({rb.reason}).")
                for eid in rb.kept_added:
                    print(f"  The alias stays on entity {eid}, because a later source gave it or the source is not known.")
            return 0

        if action == "confirm":
            ac.confirm_action(conn, args.action_id, account_id=actor_account)
            print(_json.dumps({"action_id": args.action_id, "verdict": "confirm"}) if as_json else f"Action #{args.action_id} is confirmed.")
            return 0
    except ac.AliasCorrectionError as exc:
        return _fail(str(exc))
    except ac_store.InvalidAliasCorrectionSetting as exc:
        return _fail(f"A stored alias correction setting is not correct: {exc}")
    except SweepRunning:
        return _fail("An alias correction sweep runs now. Try again when it is complete.")
    except sqlite3.OperationalError as exc:
        return _fail(f"The database is busy or locked ({exc}). Try again when the ingest is complete.")
    finally:
        conn.close()
    return _fail(f"Unknown alias-correction action: {action}")


def cmd_expand_shadow(args) -> int:
    """The shadow records of the same-subject source merge: list them, or compare the model with the human verdicts. Read only: a verdict is the decision of a person and is given in the WebUI (/admin/limits)."""
    import json as _json

    s, theme = get_effective_settings(args)
    kb_id = theme.id if theme else None
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    try:
        if args.shadow_action == "report":
            report = dbm.same_subject_shadow_report(conn, kb_id=kb_id)
            report["mode"] = s.same_subject_merge
            if args.json:
                print(_json.dumps(report, ensure_ascii=False, indent=2))
                return 0

            def pct(value: float | None) -> str:
                return "no data" if value is None else f"{value:.1%}"

            print(f"Same-subject source merge: mode {report['mode']}. {report['records']} records, "
                  f"{report['judged']} with a verdict, {report['pending']} without a verdict.")
            print(f"  model same / human same (TP): {report['tp']}   model same / human different (FP): {report['fp']}")
            print(f"  model different / human same (FN): {report['fn']}   model different / human different (TN): {report['tn']}")
            print(f"  precision {pct(report['precision'])} · recall {pct(report['recall'])} · accuracy {pct(report['accuracy'])}")
            return 0
        rows = [dict(r) for r in dbm.list_same_subject_shadow(conn, kb_id=kb_id, limit=args.limit, pending=args.pending)]
    finally:
        conn.close()
    for r in rows:
        r["same_subject"] = bool(r["same_subject"])
    summary = {
        "mode": s.same_subject_merge,
        "records": len(rows),
        "same_subject_true": sum(1 for r in rows if r["same_subject"]),
        "without_verdict": sum(1 for r in rows if r["verdict"] is None),
    }
    if args.json:
        print(_json.dumps({"summary": summary, "records": rows}, ensure_ascii=False, indent=2))
        return 0
    print(f"Same-subject source merge: mode {summary['mode']}. {summary['records']} records, "
          f"{summary['same_subject_true']} with same_subject=true, {summary['without_verdict']} without a verdict.")
    for r in rows:
        mark = "same" if r["same_subject"] else "different"
        verdict = r["verdict"] or "-"
        print(f"  #{r['id']} model [{mark}] verdict [{verdict}] (relevance {r['relevance']:.2f}, quality {r['quality']:.2f})")
        print(f"      parent {r['parent_document_id']}: {r['parent_title'] or '(no title)'}")
        print(f"      child  {r['child_document_id'] or '-'}: {r['child_title'] or '(no document)'} {r['child_url']}")
        if r["reason"]:
            print(f"      reason: {r['reason']}")
    return 0

def _run_refresh_cycle(
    base_settings: Any,
    args: Any,
    state: _ThemeLoopState,
    service_factory: Callable[[Any], Any],
) -> dict:
    services = _theme_services_for_cycle(base_settings, state, service_factory)
    enqueued = 0
    errors: list[dict] = []
    watch_candidates = list(services)
    while enqueued < args.batch and watch_candidates:
        progressed = False
        next_candidates: list[tuple[Any, Any]] = []
        for theme, service in watch_candidates:
            if enqueued >= args.batch:
                break
            try:
                count = service.enqueue_due_watch(limit=1)
            except Exception as exc:  # noqa: BLE001
                errors.append(
                    {
                        "kb_id": theme.id,
                        "theme_label": theme.label,
                        "stage": "watch",
                        "error": _loop_error_text(exc),
                    }
                )
                continue
            if count:
                progressed = True
                enqueued += count
                next_candidates.append((theme, service))
        if not progressed:
            break
        watch_candidates = next_candidates

    results, queue_errors = _run_queue_round_robin(
        services,
        batch=args.batch,
        operation=lambda service: service.run_refresh_queue(limit=1),
    )
    errors.extend({**item, "stage": "queue"} for item in queue_errors)
    return {
        "results": results,
        "errors": errors,
        "enqueued": enqueued,
        "themes": len(services),
    }


def _run_expand_cycle(
    base_settings: Any,
    args: Any,
    state: _ThemeLoopState,
    service_factory: Callable[[Any], Any],
) -> dict:
    services = _theme_services_for_cycle(base_settings, state, service_factory)
    results, errors = _run_queue_round_robin(
        services,
        batch=args.batch,
        operation=lambda service: service.run_expand_queue(limit=1),
    )
    return {"results": results, "errors": errors, "themes": len(services)}


def cmd_expand_loop(args) -> int:
    """자동 확장 큐를 interval 초마다 자동 처리(전용 컨테이너용 데몬)."""
    _set_plugin_process("expand_loop")
    from .accounts.provider_policy import refuse_personal_keys_in_this_process

    refuse_personal_keys_in_this_process()
    import time

    from .ingest.service import IngestService

    from .ops.loop_runtime import start_loop

    s = get_settings()
    state = _ThemeLoopState()
    recorder = start_loop(s.data_dir, "expand", interval=args.interval)
    print(f"claire expand-loop starts (interval={args.interval}s, batch={args.batch}). "
          "Ctrl+C stops it.", flush=True)
    while True:
        try:
            s = _with_current_runtime_config(s)
            cycle = _run_expand_cycle(s, args, state, IngestService)
            results = cycle["results"]
            if results:
                stored = sum(r.get("stored", 0) for r in results)
                print(f"[expand] {len(results)} processed, {stored} ingested", flush=True)
                _notify_expansion(results)
            else:
                print("[expand] Queue is empty; waiting", flush=True)
            for error in cycle["errors"]:
                print(
                    f"[expand] theme#{error['kb_id']} [{error['theme_label']}] error: "
                    f"{error['error']}",
                    flush=True,
                )
            recorder.cycle_ok({
                "processed": len(results),
                "ingested": sum(r.get("stored", 0) for r in results),
                "theme_errors": len(cycle["errors"]),
            })
        except Exception as e:  # noqa: BLE001
            print(f"[expand] Error: {_loop_error_text(e)}", flush=True)
            recorder.cycle_failed(_loop_error_text(e))
        time.sleep(max(60, args.interval))


def _cli_extraction_mode(args, s) -> str:
    """The extraction mode of a CLI ingest (AED4-rev): ``--extraction-mode``, or the default mode of the account when the option is not given (the server API when the account has one, else the queue of the agent plugin)."""
    from .accounts.provider_policy import context_of
    from .ingest.extraction_mode import available_extraction_modes

    chosen = getattr(args, "extraction_mode", None)
    if chosen:
        return str(chosen)
    return available_extraction_modes(s, ctx=context_of(s))[0]


def cmd_ingest(args) -> int:
    from .extract.provider import get_provider
    from .ingest.pipeline import ingest
    from .ingest.router import local_file_fetcher, local_file_path
    from .store.vectors import make_vector_store

    s, theme = get_effective_settings(args)
    if theme:
        print(f"[Theme for the ingest: #{theme.id} - {theme.label}]")
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    target_kb_id = theme.id if theme else getattr(s, "kb_id", 0)
    account_id = getattr(s, "account_id", None)
    extraction_mode = _cli_extraction_mode(args, s)
    client_staging = extraction_mode == "client"
    provider = None if client_staging else get_provider(s)
    vstore = None if client_staging else make_vector_store(conn, "brute", kb_id=target_kb_id)
    print("(mode=client-staging)" if client_staging else f"(provider={provider.name})")
    effort = getattr(args, "effort", None)
    full_content = getattr(args, "full_content", True)
    # The operator on the host typed this payload: it may name a local file. Only a CLI path gives the local file fetch function; any other payload goes through the network-safe router.
    local_path = local_file_path(args.payload)
    report = ingest(
        args.payload, conn=conn, provider=provider, vstore=vstore,
        fetch_fn=(local_file_fetcher(local_path) if local_path else None),
        inbox_kind=("file" if local_path else None),
        data_dir=s.data_dir, source="cli",
        expand_max=(0 if args.no_expand else s.expand_max),
        format=getattr(args, "format", None),
        effort=effort,
        full_content=full_content,
        kb_id=target_kb_id,
        account_id=account_id,
        extraction_mode=extraction_mode,
    )
    print(report.telegram_summary())
    _cli_ingest_renditions(conn, provider, s, report, templates=list(dict.fromkeys(getattr(args, "renditions", []) or [])), kb_id=target_kb_id, extraction_mode=extraction_mode, effort=effort)

    # 링크 확장 후보: CLI 에서는 --expand 플래그로 즉시 재귀 적재(상한 내).
    if report.candidates and args.expand and not client_staging:
        print(f"\n[expand] Ingesting {len(report.candidates)} candidates…")
        for url in report.candidates:
            sub = ingest(url, conn=conn, provider=provider, vstore=vstore,
                         data_dir=s.data_dir, source="cli-expand",
                         expand_max=0, format=getattr(args, "format", None),
                         effort=effort, full_content=full_content,
                         kb_id=target_kb_id, account_id=account_id, extraction_mode=extraction_mode)  # 2홉 방지
            print(f"  - {url}\n    {sub.telegram_summary().splitlines()[0]}")
    elif report.candidates:
        print("\n[expand] Candidate URLs (use --expand to ingest them):")
        for url in report.candidates:
            print(f"  - {url}")

    conn.close()
    return 0 if report.error is None else 1


def _cli_ingest_renditions(conn, provider, s, report, *, templates: list[str], kb_id: int, extraction_mode: str, effort: str | None) -> None:
    """The additional renditions of ``claire ingest --rendition`` (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.3 rule 1). CLI text is English."""
    if not templates:
        return
    if not report.document_id or report.error:
        print(f"RENDITIONS: not made, the ingest made no document: {', '.join(templates)}")
        return
    from .ingest import client_extraction as ce
    from .ingest.pipeline import render_additional_rendition
    from .store import document_renditions as renditions_store

    if extraction_mode == "client":
        try:
            ce.request_client_renditions(conn, kb_id=kb_id, document_id=report.document_id, templates=templates)
            conn.commit()
            print(f"RENDITIONS: queued for the agent plugin: {', '.join(templates)}")
        except ce.ClientExtractionError as exc:
            print(f"RENDITIONS: not queued ({exc.code}): {exc.message}")
        return
    doc = dbm.get_document(conn, report.document_id, kb_id=kb_id)
    have = {r.template for r in renditions_store.list_renditions(conn, report.document_id, kb_id)}
    for template in templates:
        if template in have:
            print(f"RENDITION {template}: the document has it")
            continue
        errors: list[str] = []
        ok = doc is not None and render_additional_rendition(conn, provider, doc, template=template, kb_id=kb_id, effort=effort, settings=s, out_error=errors)
        conn.commit()
        print(f"RENDITION {template}: made" if ok else f"RENDITION {template}: failed ({errors[0] if errors else 'no document'})")


def cmd_reingest(args) -> int:
    """기존 문서 또는 URL을 다시 수집하여 엔티티/관계/요약/상세를 완전히 재적재."""
    import sys
    from .store import db as dbm
    from .ingest.service import IngestService

    s, theme = get_effective_settings(args)
    if theme and not getattr(args, "json", False):
        print(f"[Theme for the new ingest: #{theme.id} - {theme.label}]")

    target = getattr(args, "target", None)
    doc_id = getattr(args, "doc_id", None)
    url = getattr(args, "url", None)
    query_target = target or doc_id or url
    if not query_target:
        print("claire reingest: [error] Give the target to ingest again (document ID, URL, or text).", file=sys.stderr)
        return 2

    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    svc = IngestService(s)

    untombstone = getattr(args, "untombstone", False)
    apply = getattr(args, "apply", False)
    dry_run = getattr(args, "dry_run", False)
    full_content = getattr(args, "full_content", True)
    effort = getattr(args, "effort", None)
    fmt = getattr(args, "format", None)
    is_json = getattr(args, "json", False)

    # 1. 툼스톤 검사 및 해제 (--untombstone 지정 시 원자적 해제)
    if untombstone:
        removed_tombstones = dbm.remove_tombstones(conn, target=query_target, doc_id=doc_id, url=url)
        if removed_tombstones and not is_json:
            print(f"[untombstone] {removed_tombstones} tombstones removed (a new ingest is permitted)")

    # 2. 스마트 타깃 리졸버로 기존 문서 검색
    matched_targets = dbm.resolve_document_targets(
        conn,
        target=target,
        doc_id=doc_id,
        url=url,
    )

    # 만약 기존 문서가 없고, target이 툼스톤에 걸려있는지 검사
    if not matched_targets and not untombstone:
        if dbm.is_tombstoned(conn, url=url or target):
            print("claire reingest: [error] Claire purged the target URL before. A tombstone blocks it.", file=sys.stderr)
            print("To permit a new ingest, add the flag --untombstone:", file=sys.stderr)
            print(f"  {cli_surface_command('reingest', chr(39) + str(query_target) + chr(39), '--untombstone', '--apply')}", file=sys.stderr)
            conn.close()
            return 1

    do_apply = apply and not dry_run

    if not do_apply:
        # Dry-Run 보고서
        if matched_targets:
            report = {
                "dry_run": True,
                "mode": "existing_document_reingest",
                "matched_count": len(matched_targets),
                "targets": matched_targets,
                "full_content": full_content,
                "effort": effort,
            }
            if is_json:
                import json
                print(json.dumps(report, ensure_ascii=False, indent=2))
                conn.close()
                return 0

            print("claire reingest: [Dry-Run] Report of the targets (nothing changes)")
            print("=" * 60)
            print(f"• Matching documents       : {len(matched_targets)}")
            print(f"• Collection size          : {'full content (no truncation)' if full_content else 'standard'}")
            if effort:
                print(f"• Effort                   : {effort}")
            print("-" * 60)
            print("Documents:")
            for m in matched_targets:
                u = m.get("url") or m.get("canonical_url") or "no-url"
                print(f"  - [{m['id']}] {m.get('title') or '(no title)'} ({u})")
                print("      Planned: refetch the source → extract entities and relations again → embed vectors → update the detail and the summary")
            print("=" * 60)
            print("[note] To ingest again, add the option --apply:")
            reingest_args = [f"'{query_target}'", "--apply"]
            if not full_content:
                reingest_args.append("--standard")
            if effort:
                reingest_args.extend(["--effort", str(effort)])
            if untombstone:
                reingest_args.append("--untombstone")
            print(f"  {cli_surface_command('reingest', *reingest_args)}")
            conn.close()
            return 0
        else:
            report = {
                "dry_run": True,
                "mode": "new_payload_ingest",
                "payload": query_target,
                "full_content": full_content,
                "effort": effort,
            }
            if is_json:
                import json
                print(json.dumps(report, ensure_ascii=False, indent=2))
                conn.close()
                return 0

            print("claire reingest: [Dry-Run] Analysis of a new ingest (no document in the database)")
            print("=" * 60)
            print(f"• Target payload           : {query_target}")
            print(f"• Collection size          : {'full content (no truncation)' if full_content else 'standard'}")
            if effort:
                print(f"• Effort                   : {effort}")
            print("=" * 60)
            print("[note] To ingest, add the option --apply:")
            print(f"  {cli_surface_command('reingest', chr(39) + str(query_target) + chr(39), '--apply')}")
            conn.close()
            return 0

    # 실행 (Apply)
    confirmed = getattr(args, "yes", False)
    if not confirmed and sys.stdin.isatty() and len(matched_targets) > 1:
        try:
            ans = input(f"\nIngest the {len(matched_targets)} documents above again? [y/N]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\nThe new ingest is cancelled.")
            conn.close()
            return 0
        if ans not in ("y", "yes"):
            print("The new ingest is cancelled.")
            conn.close()
            return 0

    conn.close()

    def _on_progress(stage: str, msg: str = "") -> None:
        if not is_json:
            if msg:
                print(f"[{stage}] {msg}", flush=True)
            else:
                print(f"[{stage}]", flush=True)

    extraction_mode = svc.resolve_extraction_mode(getattr(args, "extraction_mode", None))
    target_kb_id = theme.id if theme else getattr(s, "kb_id", 0)
    account_id = getattr(s, "account_id", None)

    if matched_targets:
        if extraction_mode == "client":
            staged_results = []
            for m in matched_targets:
                payload_url = m.get("url") or m.get("canonical_url")
                if not payload_url:
                    staged_results.append({"document_id": m["id"], "title": m.get("title"), "status": "error", "error": "no URL payload to refetch; pass --extraction-mode provider for server extraction"})
                else:
                    r = svc.refresh_document(m["id"], payload_url, format=fmt, on_progress=_on_progress, extraction_mode="client")
                    staged_results.append({"document_id": m["id"], "title": m.get("title"), **r})
            res = {"count": len(staged_results), "targets": staged_results}
        else:
            print("claire reingest: [new ingest starts] Refetch of the sources and rebuild of the knowledge graph...", flush=True)
            res = svc.regenerate_components(
                target=target,
                doc_id=doc_id,
                refetch=not full_content,
                refetch_full=full_content,
                all_components=True,
                force=True,
                effort=effort,
                format=fmt,
                on_progress=_on_progress,
            )
        if is_json:
            import json
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

        print("=" * 60)
        print(f"• Documents ingested again : {res.get('count', len(matched_targets))}")
        for t in res.get("targets", []):
            print(f"  - [{t['document_id']}] {t.get('title') or '(no title)'}")
            if t.get("refetched") or t.get("refetched_full"):
                print(f"      Source refetched: {t.get('new_len', 0):,} chars")
            if t.get("entities_created") is not None:
                print(f"      New knowledge nodes: {t.get('entities_created', 0)} · linked: {t.get('entities_linked', 0)} · relations: {t.get('relations_added', 0)}")
            if t.get("error"):
                print(f"      [error]: {t['error']}")
        return 0
    else:
        print("claire reingest: [ingest starts] Collection and build of the knowledge graph...", flush=True)
        from .extract.provider import get_provider
        from .ingest.pipeline import ingest
        from .ingest.router import local_file_fetcher, local_file_path
        from .store.vectors import make_vector_store

        conn2 = dbm.connect(s.db_file)
        dbm.init_db(conn2)
        client_staging = extraction_mode == "client"
        provider = None if client_staging else get_provider(s)
        vstore = None if client_staging else make_vector_store(conn2, "brute", kb_id=target_kb_id)
        try:
            # The operator on the host typed this payload: it may name a local file.
            local_path = local_file_path(query_target)
            report = ingest(
                query_target,
                conn=conn2,
                provider=provider,
                vstore=vstore,
                fetch_fn=(local_file_fetcher(local_path) if local_path else None),
                inbox_kind=("file" if local_path else None),
                data_dir=s.data_dir,
                source="cli-reingest",
                expand_max=(0 if args.no_expand else s.expand_max),
                format=fmt,
                effort=effort,
                full_content=full_content,
                kb_id=target_kb_id,
                account_id=account_id,
                extraction_mode=extraction_mode,
            )
            if is_json:
                import json
                print(json.dumps(report.__dict__, default=str, ensure_ascii=False, indent=2))
            else:
                print(report.telegram_summary())
            return 0 if report.error is None else 1
        finally:
            conn2.close()


def cmd_reextract(args) -> int:
    """저장된 raw_text 로 전체 또는 표(Table) 포함 문서를 재추출(프롬프트 변경 반영, 예: 한글화, 표 보존)."""
    from .ingest.service import IngestService
    from .core.progress import track_batch_progress

    s = get_settings()
    svc = IngestService(s)
    tables_only = getattr(args, "tables", False) or getattr(args, "has_tables", False)

    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    if tables_only:
        table_docs = dbm.documents_with_tables(conn, limit=args.limit, check_detail=False)
        total_docs = len(table_docs)
    else:
        total_docs = len(dbm.documents_timeline(conn, args.limit or 1000000))
    conn.close()

    if total_docs == 0:
        print("No document to extract again.")
        return 0

    try:
        with track_batch_progress(f"Extraction again ({svc.provider.name})", total_docs) as reporter:
            out = svc.reextract_all(
                rebuild=not args.no_rebuild,
                limit=args.limit,
                format=getattr(args, "format", None),
                tables_only=tables_only,
                reporter=reporter,
            )
            reporter.print_summary()
    except KeyboardInterrupt:
        return 130

    print(f"Extraction done: documents {out['docs']} · succeeded {out['ok']} · failed {out['failed']}")
    for e in out["errors"][:20]:
        print(f"  - failed {e['document_id']}: {e['error']}")
    return 0 if out["failed"] == 0 else 1


def cmd_backfill_detail(args) -> int:
    """detail(가독 렌더)이 없는 문서 또는 표(Table) 포함 문서를 채운다 — 비파괴적(그래프 불변)."""
    from .ingest.service import IngestService
    from .core.progress import track_batch_progress

    s = get_settings()
    svc = IngestService(s)
    tables_only = getattr(args, "tables", False) or getattr(args, "has_tables", False)
    fmt = getattr(args, "format", None) or "adoc"

    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    if tables_only:
        target_ids = [d["id"] for d in dbm.documents_with_tables(conn, limit=args.limit, check_detail=True)]
    elif args.force:
        target_ids = [r["id"] for r in dbm.documents_timeline(conn, args.limit or 1000000)]
    else:
        target_ids = dbm.documents_needing_detail_format(conn, fmt, args.limit)
    conn.close()

    total_docs = len(target_ids)
    if total_docs == 0:
        print("No document needs a detail backfill.")
        return 0

    try:
        with track_batch_progress(f"Detail backfill ({svc.provider.name})", total_docs) as reporter:
            out = svc.backfill_details(
                limit=args.limit,
                force=args.force,
                format=fmt,
                tables_only=tables_only,
                reporter=reporter,
            )
            reporter.print_summary()
    except KeyboardInterrupt:
        return 130

    print(f"Backfill done: targets {out['docs']} · made {out['ok']} · skipped {out['skipped']}")
    return 0


def cmd_backfill_summary(args) -> int:
    """요약(summary)이 비어있거나 누락된 기존 문서의 요약을 채운다 — 비파괴적."""
    from .ingest.service import IngestService
    from .core.progress import track_batch_progress

    s = get_settings()
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    total_docs = len(dbm.documents_timeline(conn, args.limit or 1000000))
    conn.close()

    if total_docs == 0:
        print("No document needs a summary backfill.")
        return 0

    svc = IngestService(s)
    try:
        with track_batch_progress("Summary backfill", total_docs) as reporter:
            out = svc.backfill_summaries(limit=args.limit, reporter=reporter)
            reporter.print_summary()
    except KeyboardInterrupt:
        return 130

    print(f"Summary backfill done: all {out['docs']} · new or updated {out['filled']} · kept {out['already_had']}")
    return 0


def _parse_since_timestamp(raw: str | None) -> float | None:
    """Unix seconds of a ``--since`` value: Unix seconds, or an ISO 8601 date or time. A value without an offset is UTC (TR7)."""
    if raw is None or not str(raw).strip():
        return None
    from .core.timefmt import parse_instant

    return parse_instant(str(raw))


def _format_utc_text(ts: float | None) -> str:
    """The TR1 text of Unix seconds (U4), or ``-`` when there is no time."""
    if ts is None:
        return "-"
    from .core.timefmt import utc_text

    return utc_text(float(ts))


def cmd_judge_worldview(args) -> int:
    """Judge the worldview of documents of a personal knowledge base that are not judged (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 14): one provider call for each document. ``--list`` shows the documents and makes no provider call."""
    import json

    from .accounts.provider_policy import ProviderPolicyError
    from .ingest import worldview_judgement as wj
    from .ingest.service import IngestService

    doc_id = getattr(args, "doc_id", None)
    all_flag = bool(getattr(args, "all", False))
    list_flag = bool(getattr(args, "list", False))
    as_json = bool(getattr(args, "json", False))
    if sum((bool(doc_id), all_flag, list_flag)) != 1:
        print("[!] Give one document ID, --all, or --list.")
        return 1
    if (all_flag or list_flag) and getattr(args, "kb", None) is None:
        print("[!] --all and --list need --kb (the personal knowledge base).")
        return 1
    try:
        s, kb = get_effective_settings(args, doc_target=doc_id)
    except ValueError as exc:
        print(f"[!] {exc}")
        return 1
    if kb is None:
        print(f"[!] Document '{doc_id}' is not found. Give its document ID, or --kb.")
        return 1
    svc = IngestService(s)
    if list_flag:
        conn = dbm.connect_existing(s.db_file, readonly=True)
        try:
            pending = wj.list_unjudged_documents(conn, svc.kb_id)
        except wj.WorldviewJudgementRefused as exc:
            print(f"[!] {exc.message}")
            return 1
        finally:
            conn.close()
        if as_json:
            print(json.dumps({"kb_id": svc.kb_id, "documents": pending}, ensure_ascii=False, indent=2))
        else:
            print(f"Documents without a worldview judgement: {len(pending)}")
            for did in pending:
                print(f"  {did}")
        return 0

    def _progress(position: int, total: int, document_id: str) -> None:
        if not as_json:
            print(f"[{position}/{total}] {document_id}", flush=True)

    try:
        result = svc.judge_worldviews(document_ids=[doc_id] if doc_id else None, all_unjudged=all_flag, on_progress=_progress)
    except LookupError:
        print(f"[!] Document '{doc_id}' is not in the knowledge base.")
        return 1
    except wj.WorldviewJudgementRefused as exc:
        print(f"[!] {exc.message}")
        return 1
    except ProviderPolicyError as exc:
        print(f"[!] The provider refused the call: {exc}")
        return 1
    if as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        for item in result["documents"]:
            print(f"{item['document_id']}: {item['status']} (entities {item['entities_judged']}, relations {item['relations_judged']}, fictional statements {item['fictional_statements']}, evidence rows {item['evidence_rows_written']})")
            for key in ("not_judged", "unmapped", "conflicts"):
                for line in item[key]:
                    print(f"  {key}: {line}")
            if item["error"]:
                print(f"  error: {item['error']}")
        counts = {k: v for k, v in result["counts"].items() if v}
        print(f"Result: {counts or 'no documents'}" + (" (cancelled)" if result["cancelled"] else "") + (f" (stopped: {result['stopped_reason']})" if result["stopped_reason"] else ""))
    failed = result["counts"].get(wj.STATUS_FAILED, 0) + result["counts"].get(wj.STATUS_CHANGED, 0)
    return 1 if failed or result["stopped_reason"] else 0


def cmd_regenerate(args) -> int:
    """Selectively regenerate document summary, detail, or graph components (dry-run by default; --apply writes)."""
    import json
    import shlex

    from .extract.rendition_templates import RENDITION_TEMPLATE_IDS
    from .ingest.service import IngestService
    from .core.progress import track_batch_progress
    from .store.knowledge_base import KnowledgeBaseNotFound, get_kb_manager

    kb_ref = getattr(args, "kb", None)
    theme_ref = getattr(args, "theme", None)
    target = getattr(args, "target", None)
    token = getattr(args, "token", None)
    doc_id = getattr(args, "doc_id", None)
    comp = getattr(args, "component", None)
    summary_flag = bool(getattr(args, "summary", False))
    detail_flag = bool(getattr(args, "detail", False))
    graph_flag = bool(getattr(args, "graph", False))
    all_flag = bool(getattr(args, "all", False))
    graph_only_flag = bool(getattr(args, "graph_only", False))
    graph_only = (comp == "graph-only") or graph_only_flag
    reset_graph = bool(getattr(args, "reset_graph", False))
    corrupted = bool(getattr(args, "corrupted", False))
    missing_summary = bool(getattr(args, "missing_summary", False) or getattr(args, "missing", False))
    tables = bool(getattr(args, "tables", False) or getattr(args, "has_tables", False))
    only_contradictions = bool(getattr(args, "contradictions", False))
    shared_kb_sources_ref = getattr(args, "shared_kb_sources", None)
    model_filter = getattr(args, "model", None)
    exclude_model_filter = getattr(args, "exclude_model", None)
    since_raw = getattr(args, "since", None)
    all_themes = bool(getattr(args, "all_themes", False))
    refetch = bool(getattr(args, "refetch", False))
    refetch_full = bool(getattr(args, "refetch_full", False))
    apply = bool(getattr(args, "apply", False))
    effort = getattr(args, "effort", None)
    fmt = getattr(args, "format", None)
    include_renditions = bool(getattr(args, "renditions", False))

    if comp in ("detail", "format"):
        detail = True
        summary = False
        graph = False
        all_comp = False
    elif comp == "summary":
        summary = True
        detail = False
        graph = False
        all_comp = False
    elif comp == "graph":
        graph = True
        summary = False
        detail = False
        all_comp = False
    elif comp == "graph-only":
        summary = False
        detail = False
        graph = False
        all_comp = False
    elif comp == "all":
        all_comp = True
        summary = False
        detail = False
        graph = False
    else:
        summary = summary_flag
        detail = detail_flag
        graph = graph_flag
        all_comp = all_flag

    # Fail-closed CLI validation before provider or service creation.
    if kb_ref is not None and theme_ref is not None:
        print("[!] Cannot specify both --kb and --theme/-t.")
        return 1
    if graph_only and (
        summary_flag
        or detail_flag
        or all_flag
        or include_renditions
        or refetch
        or refetch_full
        or comp in ("summary", "detail", "all", "graph", "format")
    ):
        print("[!] --graph-only cannot be combined with summary, detail, all, renditions, or refetch options.")
        return 1
    if include_renditions and not (detail or graph or all_comp or refetch or refetch_full):
        print("[!] --renditions requires a component that regenerates the body (--detail, --graph, or --all).")
        return 1
    if reset_graph:
        has_kb_ref = (kb_ref is not None and str(kb_ref).strip() != "") or (theme_ref is not None and str(theme_ref).strip() != "")
        if not has_kb_ref:
            print("[!] --reset-graph requires an explicit --kb or -t/--theme target.")
            return 1
        if all_themes:
            print("[!] --reset-graph cannot be combined with --all-themes.")
            return 1
        if any((target, token, doc_id, corrupted, missing_summary, tables, only_contradictions, shared_kb_sources_ref is not None, model_filter is not None, exclude_model_filter is not None, since_raw is not None)):
            print("[!] --reset-graph rebuilds the full target KB and cannot be combined with single-document or partial filters.")
            return 1
        if not (graph_only or graph or all_comp):
            print("[!] --reset-graph requires --graph-only, --graph, or --all.")
            return 1

    try:
        since_ts = _parse_since_timestamp(since_raw)
    except ValueError as exc:
        print(f"[!] Invalid --since timestamp: {exc}")
        return 1

    shared_kb_id: int | None = None
    if shared_kb_sources_ref is not None and str(shared_kb_sources_ref).strip() != "":
        base_s_shared = _with_current_runtime_config(get_settings())
        tm_shared = get_kb_manager(base_s_shared)
        try:
            shared_kb_info = tm_shared.resolve_cli_kb(str(shared_kb_sources_ref).strip(), allow_partial_label=True)
        except (KnowledgeBaseNotFound, ValueError, KeyError):
            print(f"[!] Shared knowledge base not found: {shared_kb_sources_ref}")
            return 1
        if not getattr(shared_kb_info, "is_shared", False):
            print(f"[!] Knowledge base is not a shared KB: {shared_kb_sources_ref}")
            return 1
        shared_kb_id = int(shared_kb_info.id)

    skipped_shared: list[Any] = []
    if all_themes and theme_ref is None and kb_ref is None:
        base_s = _with_current_runtime_config(get_settings())
        tm = get_kb_manager(base_s)
        all_kbs = tm.list_kbs()
        personal_kbs = [kb for kb in all_kbs if not getattr(kb, "is_shared", False)]
        skipped_shared = [kb for kb in all_kbs if getattr(kb, "is_shared", False)]
        service_entries: list[tuple[Any | None, IngestService]] = [
            (
                kb,
                IngestService(
                    tm.get_settings_for_kb(kb.id, base_s),
                    kb_id=kb.id,
                    account_id=getattr(kb, "account_id", None),
                ),
            )
            for kb in personal_kbs
        ]
        theme = None
    else:
        try:
            s, theme = get_effective_settings(args, strict_kb_match=reset_graph)
        except ValueError as exc:
            print(f"[!] {exc}")
            return 1
        service_entries = [(theme, IngestService(s))]
        if theme and not getattr(args, "json", False):
            kb_num = ids.format_public_id(theme.number) if getattr(theme, "number", None) else "-"
            kb_kind = "shared" if getattr(theme, "is_shared", False) else "personal"
            kb_label = theme.label or ("personal" if getattr(theme, "is_personal", False) else "")
            print(f"[KB to regenerate: {kb_num} (#{theme.id}, {kb_kind}) - {kb_label}]")

    def _run_service_regen(svc: IngestService, *, force_apply: bool, reporter: Any | None = None) -> dict[str, Any]:
        return svc.regenerate_components(
            target=target,
            token=token,
            doc_id=doc_id,
            summary=summary,
            detail=detail,
            graph=graph,
            graph_only=graph_only,
            reset_graph=reset_graph,
            all_components=all_comp,
            corrupted_summary=corrupted,
            missing_summary=missing_summary,
            tables=tables,
            only_contradictions=only_contradictions,
            shared_kb_id=shared_kb_id,
            model=model_filter,
            exclude_model=exclude_model_filter,
            since=since_ts,
            refetch=refetch,
            refetch_full=refetch_full,
            force=force_apply,
            effort=effort,
            format=fmt,
            renditions=RENDITION_TEMPLATE_IDS if include_renditions else None,
            reporter=reporter,
        )

    def _merge_regen_results(per_kb: list[tuple[Any | None, dict[str, Any]]], *, dry_run: bool) -> dict[str, Any]:
        if len(per_kb) == 1 and not all_themes:
            return per_kb[0][1]
        merged_targets: list[dict[str, Any]] = []
        merged_counts: dict[str, int] = {}
        total_docs = 0
        mismatch_total = 0
        failed_total = 0
        merged_errors: list[dict[str, Any]] = []
        errors: list[str] = []
        first_res: dict[str, Any] = per_kb[0][1] if per_kb else {}
        for _kb, item_res in per_kb:
            merged_targets.extend(item_res.get("targets") or [])
            for m_name, cnt in (item_res.get("model_counts") or {}).items():
                merged_counts[m_name] = merged_counts.get(m_name, 0) + int(cnt)
            total_docs += int(item_res.get("total_documents") or 0)
            mismatch_total += int(item_res.get("mismatch_count") or 0)
            failed_total += int(item_res.get("failed_count") or 0)
            merged_errors.extend(item_res.get("errors") or [])
            if item_res.get("error"):
                errors.append(str(item_res["error"]))
        sorted_counts = dict(sorted(merged_counts.items(), key=lambda kv: (-kv[1], kv[0])))
        out: dict[str, Any] = {
            "dry_run": dry_run,
            "graph_only": graph_only,
            "reset_graph": reset_graph,
            "count": len(merged_targets),
            "targets": merged_targets,
            "failed_count": failed_total,
            "errors": merged_errors,
            "provider": first_res.get("provider", "unknown"),
            "model": first_res.get("model", "unknown"),
            "effort": first_res.get("effort", "default"),
            "effective_source": first_res.get("effective_source", "admin"),
            "all_themes": True,
            "themes_scanned": len(per_kb),
            "skipped_shared_kbs": [kb.id for kb in skipped_shared],
        }
        if sorted_counts:
            out["model_counts"] = sorted_counts
            out["total_documents"] = total_docs
            out["mismatch_count"] = mismatch_total
        if not merged_targets:
            out["error"] = errors[0] if errors else "No matching documents found."
        return out

    if not apply:
        per_kb_dry = [(kb, _run_service_regen(svc, force_apply=False)) for kb, svc in service_entries]
        res = _merge_regen_results(per_kb_dry, dry_run=True)

        if getattr(args, "json", False):
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

        if skipped_shared:
            print(f"[note] Skipped {len(skipped_shared)} shared knowledge base(s) (write operations require personal KB).")
        if res.get("model_counts"):
            summary_parts = ", ".join(f"{m}={c}" for m, c in res["model_counts"].items())
            mismatch_note = f" (mismatch: {res['mismatch_count']})" if res.get("mismatch_count") else ""
            print(f"• Model distribution (total={res.get('total_documents', 0)}): {summary_parts}{mismatch_note}")
        print(f"• Execution target   : provider={res.get('provider')} model={res.get('model')} effort={res.get('effort')} source={res.get('effective_source', 'admin')}")
        scope = res.get("reset_scope")
        if isinstance(scope, dict):
            print("• Graph reset scope  :")
            print(f"    Entities / relations / embeddings       : {scope.get('entities', 0)} / {scope.get('relations', 0)} / {scope.get('embeddings', 0)}")
            print(f"    Propositions / evidence / proposals     : {scope.get('propositions', 0)} / {scope.get('proposition_evidence', 0)} / {scope.get('proposals', 0)}")
            print(f"    Outbound bridges (total/preserved/ingest): {scope.get('outbound_bridges_total', 0)} / {scope.get('outbound_bridges_preserved', 0)} / {scope.get('outbound_bridges_ingest', 0)} (suggestions={scope.get('outbound_bridge_suggestions', 0)})")
            print(f"    Inbound bridges / pending suggestions   : {scope.get('inbound_bridges', 0)} / {scope.get('inbound_bridge_suggestions', 0)}")
            print(f"    Preserved extractions / renditions      : {scope.get('extractions_preserved', 0)} / {scope.get('renditions_preserved', 0)}")

        if res.get("error"):
            print(f"[!] {res['error']}")
            return 0

        print("claire: [Dry-Run] Diagnosis of the document components to regenerate")
        print("=" * 60)
        print(f"• Documents found or selected: {res['count']}")
        for idx, t in enumerate(res["targets"], 1):
            print(f"[{idx}] {t['title']} ({t['document_id']})")
            if t.get("canonical_url"):
                print(f"    URL: {t['canonical_url']}")
            if t.get("current_model") is not None or t.get("kb_id") is not None:
                print(
                    f"    Model: {t.get('current_model') or '(none)'} "
                    f"(provider: {t.get('current_provider') or '-'}, "
                    f"effort: {t.get('applied_effort') or '-'}, "
                    f"kb: #{t.get('kb_id', 0)}, "
                    f"source: {t.get('source') or '-'}, "
                    f"extracted: {_format_utc_text(t.get('extraction_created_at'))})"
                )
            if t.get("lineage_mismatch"):
                print(f"    [!] Model lineage mismatch: extractions.model={t.get('current_model')} vs lineage={t.get('lineage_models')}")
            if t.get("is_error_page"):
                print("    [!] The source looks like an SSL or security error page (use --refetch or --refetch-full)")
            if t.get("summary_corrupted"):
                print("    [!] The summary has AsciiDoc or other markup")
            if t.get("summary_preface"):
                print("    [!] The summary looks like a preface or an introduction")
            if t.get("total_tables"):
                print(f"    [📊] {t['total_tables']} tables found (source: {t.get('raw_tables_count',0)}, detail: {t.get('detail_tables_count',0)})")
                if t.get("table_preview"):
                    first_line = t["table_preview"].splitlines()[0]
                    print(f"         Table preview: {first_line}")
            summ_preview = (t['current_summary'][:150] + '...') if len(t['current_summary']) > 150 else t['current_summary']
            print(f"    Current summary: {summ_preview}")
            print(f"    Planned actions: {', '.join(t['actions'])}")
        print("=" * 60)
        print("To regenerate and write to the database, add the flag --apply:")
        hint_parts: list[str] = []
        if kb_ref is not None:
            hint_parts.append(f"--kb {shlex.quote(str(kb_ref))}")
        elif theme_ref is not None:
            hint_parts.append(f"--theme {shlex.quote(str(theme_ref))}")
        if all_themes:
            hint_parts.append("--all-themes")
        if doc_id:
            hint_parts.append(f"--doc-id {doc_id}")
        elif target:
            hint_parts.append(target)
        if model_filter:
            hint_parts.append(f"--model {model_filter}")
        if exclude_model_filter:
            hint_parts.append(f"--exclude-model {exclude_model_filter}")
        if since_raw:
            hint_parts.append(f"--since {since_raw}")
        if only_contradictions:
            hint_parts.append("--contradictions")
        if shared_kb_sources_ref:
            hint_parts.append(f"--shared-kb-sources {shlex.quote(str(shared_kb_sources_ref))}")
        comp_hint = "--graph-only" if graph_only else ("--detail" if detail else ("--summary" if summary else ("--graph" if graph else "--all")))
        hint_parts.append(comp_hint)
        if reset_graph:
            hint_parts.append("--reset-graph")
        if include_renditions:
            hint_parts.append("--renditions")
        hint_parts.append("--apply")
        if reset_graph:
            hint_parts.append("--yes")
        print("  " + cli_surface_command("regenerate", *hint_parts))
        return 0

    # Apply execution: diagnose target count first, then run with progress tracking
    per_kb_diag = [(kb, svc, _run_service_regen(svc, force_apply=False)) for kb, svc in service_entries]
    diag = _merge_regen_results([(kb, r) for kb, _svc, r in per_kb_diag], dry_run=True)
    if diag.get("error"):
        if getattr(args, "json", False):
            print(json.dumps(diag, ensure_ascii=False, indent=2))
            return 1
        print(f"[!] {diag['error']}")
        return 1

    if reset_graph and not getattr(args, "yes", False):
        if not sys.stdin.isatty():
            print("[!] --reset-graph with --apply in a non-interactive environment requires --yes (-y).")
            return 1
        scope = diag.get("reset_scope") or {}
        kb_desc = f"#{theme.id} ({theme.label or 'personal'})" if theme else "target KB"
        print(f"[warning] Graph reset will rebuild {diag.get('count', 0)} document(s) in KB {kb_desc}:")
        print(f"  entities={scope.get('entities', 0)}, relations={scope.get('relations', 0)}, embeddings={scope.get('embeddings', 0)}, propositions={scope.get('propositions', 0)}")
        print(f"  outbound bridges preserved={scope.get('outbound_bridges_preserved', 0)}, ingest={scope.get('outbound_bridges_ingest', 0)}; inbound bridges={scope.get('inbound_bridges', 0)}")
        print(f"  extractions preserved={scope.get('extractions_preserved', 0)}, renditions preserved={scope.get('renditions_preserved', 0)}")
        try:
            answer = input("Proceed with SQLite checkpoint, graph reset, and rebuild? [y/N]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\nAborted.")
            return 1
        if answer not in ("y", "yes"):
            print("Aborted.")
            return 1

    total_targets = diag.get("count", 0)
    per_kb_apply: list[tuple[Any | None, dict[str, Any]]] = []
    try:
        with track_batch_progress("Regeneration of document components", total_targets) as reporter:
            for kb, svc, item_diag in per_kb_diag:
                if item_diag.get("count", 0) <= 0:
                    continue
                per_kb_apply.append((kb, _run_service_regen(svc, force_apply=True, reporter=reporter)))
            reporter.print_summary()
    except KeyboardInterrupt:
        return 130

    res = _merge_regen_results(per_kb_apply, dry_run=False)

    if getattr(args, "json", False):
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 1 if int(res.get("failed_count", 0) or 0) > 0 else 0

    print("claire: Regeneration of the document components is complete")
    print("=" * 60)
    print(f"• Documents updated: {res['count']}")
    print(f"• Provider         : {res.get('provider')} (model: {res.get('model')}, effort: {res.get('effort')}, source: {res.get('effective_source', 'admin')})")
    if res.get("checkpoint_path"):
        print(f"• Checkpoint       : {res['checkpoint_path']}")
    if res.get("reset_counts"):
        rc = res["reset_counts"]
        print(f"• Reset counts     : entities={rc.get('entities', 0)}, relations={rc.get('relations', 0)}, embeddings={rc.get('embeddings', 0)}, propositions={rc.get('propositions', 0)}")
    if res.get("bridges_restored") is not None:
        br = res["bridges_restored"]
        print(f"• Outbound bridges : restored={br.get('restored', 0)}, unmatched={br.get('unmatched', 0)}, refused={br.get('refused', 0)}")
    if res.get("inbound_bridges") is not None:
        ib = res["inbound_bridges"]
        print(f"• Inbound bridges  : rebound={ib.get('rebound', 0)}, staled={ib.get('staled', 0)}, suggestions_cleared={ib.get('suggestions_cleared', 0)}")
    if res.get("failed_count"):
        print(f"• Failed documents : {res['failed_count']}")
    for idx, t in enumerate(res["targets"], 1):
        print(f"[{idx}] {t['title']} ({t['document_id']})")
        if t.get("error"):
            print(f"    [!] Error: {t['error']}")
        if t.get("refetched_full"):
            print(f"    Source refetched (full length): done ({t.get('new_len', 0)} chars)")
        elif t.get("refetched"):
            print(f"    Source refetched (with length limit): done ({t.get('new_len', 0)} chars)")
        elif t.get("refetch_error"):
            print(f"    [!] Source refetch failed: {t.get('refetch_error')}")
        if t.get("total_tables"):
            print(f"    Tables kept or extracted: {t['total_tables']} tables")
        if t.get("entities_created") or t.get("entities_linked"):
            created = t.get("entities_created", 0)
            linked = t.get("entities_linked", 0)
            names = (t.get("new_entity_names") or []) + (t.get("linked_entity_names") or [])
            preview = ", ".join(names[:6]) + ("..." if len(names) > 6 else "")
            print(f"    Node extraction: new {created} · linked {linked} ({preview})")
        if t.get("relations_added"):
            print(f"    Relations stored: {t.get('relations_added')}")
        if t.get("new_summary"):
            print(f"    New summary: {t['new_summary']}")
        if t.get("renditions"):
            parts = [f"{r['template']} ({r['state']})" for r in t["renditions"]]
            print(f"    Renditions: {', '.join(parts)}")
    print("=" * 60)
    return 1 if int(res.get("failed_count", 0) or 0) > 0 else 0


def cmd_reprocess(args) -> int:
    """통합 문서 재처리(Reprocess): 요약, 상세, 그래프, 포맷 등 파생 데이터 일괄 갱신."""
    component = getattr(args, "component", "all") or "all"
    scope = getattr(args, "scope", "all") or "all"

    if component == "summary":
        setattr(args, "summary", True)
    elif component == "detail":
        setattr(args, "detail", True)
    elif component == "graph":
        setattr(args, "graph", True)
    elif component == "format":
        setattr(args, "detail", True)
    else:  # all
        setattr(args, "all", True)

    if scope == "corrupted":
        setattr(args, "corrupted", True)
    elif scope == "tables":
        setattr(args, "tables", True)
    elif scope == "missing":
        if component in ("summary", "all"):
            setattr(args, "missing_summary", True)
        if not hasattr(args, "force") or not getattr(args, "force", False):
            setattr(args, "force", False)

    return cmd_regenerate(args)


def cmd_summary_regenerate(args) -> int:
    """문서 요약 전용 재생성."""
    setattr(args, "summary", True)
    return cmd_regenerate(args)


def cmd_format_status(args) -> int:
    """문서 상세 렌더링 포맷(detail_format) 진단 현황을 출력."""
    import json

    s = get_settings()
    target_format = getattr(args, "format", None) or "adoc"
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    try:
        status = dbm.get_format_status(conn, target_format)
        if getattr(args, "json", False):
            print(json.dumps(status, ensure_ascii=False, indent=2))
        else:
            fmt_label = status["target_format"].upper()
            print(f"Target format    : {fmt_label}")
            print(f"Documents        : {status['total_docs']}")
            print(f"  - In the target format: {status['matching_docs']}")
            print(f"  - In another format   : {status['mismatched_docs']}")
            print(f"  - Without detail      : {status['missing_detail_docs']}")
            print(f"Migration targets: {status['target_docs']} (needs_migration={status['needs_migration']})")
        return 0
    finally:
        conn.close()


def cmd_format_migrate(args) -> int:
    """문서 렌더링 포맷(detail) 마이그레이션 진단 및 적용 (기본: dry-run, --apply 로 적용)."""
    import sys
    from .ingest.service import IngestService

    s = get_settings()
    target_format = getattr(args, "format", None) or "adoc"
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    try:
        status = dbm.get_format_status(conn, target_format)
    finally:
        conn.close()

    fmt_label = status["target_format"].upper()
    other_label = "MD" if status["target_format"] == "adoc" else "ADOC"

    if getattr(args, "json", False):
        import json

        print(json.dumps(status, ensure_ascii=False, indent=2))
        return 0

    print("claire: [Format migration status]")
    print("=" * 60)
    print(f"• Target format            : {fmt_label}")
    print(f"• Documents                : {status['total_docs']}")
    print(f"  - In the target format   : {status['matching_docs']} ({fmt_label})")
    print(f"  - In another format      : {status['mismatched_docs']} ({other_label})")
    print(f"  - Without detail         : {status['missing_detail_docs']}")
    print(f"• Migration targets        : {status['target_docs']}")
    print("=" * 60)

    apply = getattr(args, "apply", False)
    dry_run = getattr(args, "dry_run", False)

    if not apply or dry_run:
        print("\n[note] This was a Dry-Run. Nothing is changed.")
        print("To apply the migration, use the option --apply:")
        print(f"  {cli_surface_command('format-migrate', '--apply', '--format', str(status['target_format']))}")
        return 0

    if status["target_docs"] == 0:
        print(f"\n[✓] All documents are in the target format ({fmt_label}). No migration is necessary.")
        return 0

    confirmed = getattr(args, "yes", False)
    if not confirmed:
        if sys.stdin.isatty():
            try:
                answer = input(f"\nDo the format migration of the plan above? [y/N]: ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                print("\nThe migration is cancelled.")
                return 0
            if answer not in ("y", "yes"):
                print("The migration is cancelled.")
                return 0
        else:
            print("\nIn a non-interactive environment, add the option --yes (-y):")
            print(f"  {cli_surface_command('format-migrate', '--apply', '--yes', '--format', str(status['target_format']))}")
            return 2

    svc = IngestService(s)
    from .core.progress import track_batch_progress

    try:
        with track_batch_progress(f"Format migration ({fmt_label})", status["target_docs"]) as reporter:
            out = svc.backfill_details(limit=0, force=False, format=status["target_format"], reporter=reporter)
            reporter.print_summary()
    except KeyboardInterrupt:
        return 130

    print(f"[✓] Format migration done: targets {out['docs']} · made {out['ok']} · skipped {out['skipped']}")
    return 0


def cmd_truncation_status(args) -> int:
    """원문 절단(슬라이싱) 현황 및 메타데이터 누락 상태 점검/출력."""
    import json
    import sys
    from .store import db as dbm

    s = get_settings()
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    try:
        raw_target = getattr(args, "target", None) or getattr(args, "doc_id", None)
        target_doc_id = None
        if raw_target:
            try:
                doc_info = dbm.resolve_single_document_target(conn, raw_target)
                if not doc_info:
                    print(f"Document not found: {raw_target}", file=sys.stderr)
                    return 1
                target_doc_id = doc_info["id"]
            except ValueError as e:
                print(f"[!] {e}", file=sys.stderr)
                return 1

        res = dbm.scan_truncation_status(conn, doc_id=target_doc_id)
    finally:
        conn.close()

    if getattr(args, "json", False):
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    print("claire: [Source truncation and metadata status]")
    print("=" * 65)
    print(f"• Documents examined            : {res['total_documents']}")
    print(f"  - Complete sources            : {res['intact_count']}")
    print(f"  - Truncated, recorded         : {res['recorded_truncated_count']} (raw_truncated=True)")
    print(f"  - Truncated, not recorded     : {res['unmarked_truncated_count']} (to backfill)")
    print("=" * 65)

    if res["unmarked_truncated_count"] > 0:
        print("\n[!] Documents that are possibly truncated and have no metadata:")
        for item in res["unmarked_items"]:
            reasons_str = ", ".join(item["reasons"])
            print(f"  • [{item['id']}] '{item['title']}' ({item['source_type']})")
            print(f"    - Length: stored {item['raw_len']} chars (prose {item['prose_len']} chars, {item['table_count']} tables)")
            print(f"    - Reasons: {reasons_str}")
        print("\n[note] To add the metadata to these documents, run this command:")
        print(f"  {cli_surface_command('truncation-backfill', '--apply')}")
    else:
        print("\n[✓] No truncated document is without metadata. All documents are correct.")

    return 0


def cmd_truncation_backfill(args) -> int:
    """메타데이터를 누락한 절단 문서에 raw_truncated를 소급 갱신."""
    import json
    import sys
    from .store import db as dbm

    s = get_settings()
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    try:
        raw_target = getattr(args, "target", None) or getattr(args, "doc_id", None)
        target_doc_id = None
        if raw_target:
            try:
                doc_info = dbm.resolve_single_document_target(conn, raw_target)
                if not doc_info:
                    print(f"Document not found: {raw_target}", file=sys.stderr)
                    return 1
                target_doc_id = doc_info["id"]
            except ValueError as e:
                print(f"[!] {e}", file=sys.stderr)
                return 1

        force = getattr(args, "force", False)
        mark_refresh = getattr(args, "mark_refresh", False)
        scan = dbm.scan_truncation_status(conn, doc_id=target_doc_id)
    finally:
        conn.close()

    target_count = len(scan["unmarked_items"]) if not force else scan["total_documents"]
    is_json = getattr(args, "json", False)

    if is_json and not getattr(args, "apply", False):
        print(json.dumps({"dry_run": True, "target_count": target_count, "items": scan["unmarked_items"]}, ensure_ascii=False, indent=2))
        return 0

    if not is_json:
        print("claire: [Backfill of the truncation metadata]")
        print("=" * 65)
        print(f"• Documents                  : {scan['total_documents']}")
        print(f"• Documents to update        : {target_count}")
        print(f"• Options                    : force={force}, mark_refresh={mark_refresh}")
        print("=" * 65)

    if target_count == 0:
        if is_json:
            print(json.dumps({"scanned_total": scan["total_documents"], "updated_count": 0, "refreshed_count": 0, "items": []}, ensure_ascii=False, indent=2))
        else:
            print("\n[✓] No document needs the backfill.")
        return 0

    apply = getattr(args, "apply", False)
    dry_run = getattr(args, "dry_run", False)

    if not apply or dry_run:
        print(f"\n[note] This was a Dry-Run. Claire only examined {target_count} targets.")
        for it in scan["unmarked_items"][:10]:
            print(f"  - [{it['id']}] '{it['title']}' ({it['source_type']}, {it['raw_len']} chars)")
        if target_count > 10:
            print(f"  ... and {target_count - 10} more")
        print("\nTo add the metadata, use the option --apply:")
        hint_args = ["--apply"]
        if mark_refresh:
            hint_args.append("--mark-refresh")
        if force:
            hint_args.append("--force")
        if raw_target:
            hint_args.extend(["--target", str(raw_target)])
        print(f"  {cli_surface_command('truncation-backfill', *hint_args)}")
        return 0

    confirmed = getattr(args, "yes", False)
    if not confirmed:
        if sys.stdin.isatty():
            try:
                answer = input(f"\nAdd the metadata to the {target_count} documents above? [y/N]: ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                print("\nThe backfill is cancelled.")
                return 0
            if answer not in ("y", "yes"):
                print("The backfill is cancelled.")
                return 0
        else:
            print("\nIn a non-interactive environment, add the option --yes (-y):")
            print(f"  {cli_surface_command('truncation-backfill', '--apply', '--yes')}")
            return 2

    conn2 = dbm.connect(s.db_file)
    dbm.init_db(conn2)
    try:
        res = dbm.backfill_truncation_metadata(
            conn2, doc_id=target_doc_id, force=force, mark_refresh=mark_refresh
        )
    finally:
        conn2.close()

    if getattr(args, "json", False):
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    print(f"\n[✓] Backfill done: metadata of {res['updated_count']} documents updated" +
          (f" ({res['refreshed_count']} queued for a new collection)" if mark_refresh else ""))
    return 0


def cmd_stt_scan(args) -> int:
    """STT 적용 문서 및 절단/본문 작성 상태를 진단/스캔."""
    import json
    import sys
    from .store import db as dbm

    s = get_settings()
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    try:
        raw_target = getattr(args, "target", None) or getattr(args, "doc_id", None)
        target_doc_id = None
        if raw_target:
            try:
                doc_info = dbm.resolve_single_document_target(conn, raw_target)
                if not doc_info:
                    print(f"Document not found: {raw_target}", file=sys.stderr)
                    return 1
                target_doc_id = doc_info["id"]
            except ValueError as e:
                print(f"[!] {e}", file=sys.stderr)
                return 1

        scan = dbm.scan_stt_documents(conn, doc_id=target_doc_id)
    finally:
        conn.close()

    is_json = getattr(args, "json", False)
    if is_json:
        print(json.dumps(scan, ensure_ascii=False, indent=2))
        return 0

    print("claire: [Scan of speech recognition (STT) documents for truncation and body]")
    print("=" * 68)
    print(f"• Documents                        : {scan['total_documents']:,}")
    print(f"• STT documents found              : {scan['stt_detected_count']:,} (recorded before: {scan['recorded_stt_count']:,})")
    print(f"  - Complete STT documents         : {scan['stt_intact_count']:,}")
    print(f"  - Partly truncated STT documents : {scan['stt_truncated_count']:,}")
    print(f"  - ⚠️ Body written from a truncated source: {scan['stt_truncated_with_detail_count']:,}")
    print("=" * 68)

    if scan["stt_truncated_count"] == 0:
        print("\n[✓] No STT document is truncated. All STT documents are complete.")
        return 0

    print(f"\n[⚠️ Partly truncated STT documents ({scan['stt_truncated_count']})]:")
    for it in scan["stt_truncated_items"][:20]:
        reasons = ", ".join(it.get("stt_trunc_reasons", []))
        detail_mark = " [body written ⚠️]" if it.get("has_detail") else " [no body]"
        print(f"  • [{it['id']}] '{it['title']}'{detail_mark}")
        print(f"    - Reason: {reasons}")
        print(f"    - To recover: {cli_surface_command('video-reprocess', '--doc-id', str(it['id']), '--apply', '--full-content')}")

    if scan["stt_truncated_count"] > 20:
        print(f"  ... and {scan['stt_truncated_count'] - 20} more")

    return 0


def cmd_stt_backfill(args) -> int:
    """STT가 적용된 기존 문서를 스캔하여 is_stt 메타데이터 및 STT 태그를 소급 갱신."""
    import json
    import sys
    from .store import db as dbm

    s = get_settings()
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    try:
        raw_target = getattr(args, "target", None) or getattr(args, "doc_id", None)
        target_doc_id = None
        if raw_target:
            try:
                doc_info = dbm.resolve_single_document_target(conn, raw_target)
                if not doc_info:
                    print(f"Document not found: {raw_target}", file=sys.stderr)
                    return 1
                target_doc_id = doc_info["id"]
            except ValueError as e:
                print(f"[!] {e}", file=sys.stderr)
                return 1

        force = getattr(args, "force", False)
        scan = dbm.scan_stt_documents(conn, doc_id=target_doc_id)
    finally:
        conn.close()

    target_count = scan["stt_detected_count"] if force else scan["unmarked_stt_count"]
    target_items = scan["stt_documents"] if force else scan["unmarked_items"]
    is_json = getattr(args, "json", False)

    if is_json and not getattr(args, "apply", False):
        print(json.dumps({"dry_run": True, "target_count": target_count, "items": target_items}, ensure_ascii=False, indent=2))
        return 0

    if not is_json:
        print("claire: [Backfill of the STT metadata]")
        print("=" * 65)
        print(f"• Documents                  : {scan['total_documents']}")
        print(f"• STT documents found        : {scan['stt_detected_count']} (recorded before: {scan['recorded_stt_count']})")
        print(f"• Truncated STT documents    : {scan['stt_truncated_count']} (with body: {scan['stt_truncated_with_detail_count']})")
        print(f"• Documents to update        : {target_count}")
        print(f"• Options                    : force={force}")
        print("=" * 65)

    if target_count == 0:
        if is_json:
            print(json.dumps({"scanned_total": scan["total_documents"], "updated_count": 0, "items": []}, ensure_ascii=False, indent=2))
        else:
            print("\n[✓] No STT document needs the backfill.")
        return 0

    apply = getattr(args, "apply", False)
    dry_run = getattr(args, "dry_run", False)

    if not apply or dry_run:
        print(f"\n[note] This was a Dry-Run. Claire only examined {target_count} targets.")
        for it in target_items[:10]:
            reasons_str = ", ".join(it["reasons"])
            print(f"  - [{it['id']}] '{it['title']}' ({it['source_type']}) → reason: {reasons_str}")
        if target_count > 10:
            print(f"  ... and {target_count - 10} more")
        print("\nTo add the metadata, use the option --apply:")
        hint_args = ["--apply"]
        if force:
            hint_args.append("--force")
        if raw_target:
            hint_args.append(str(raw_target))
        print(f"  {cli_surface_command('stt-backfill', *hint_args)}")
        return 0

    conn = dbm.connect(s.db_file)
    try:
        res = dbm.backfill_stt_metadata(
            conn,
            doc_id=target_doc_id,
            force=force,
        )
    finally:
        conn.close()

    if is_json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    print(f"\n[✓] STT metadata backfill done: {res['updated_count']} documents updated")
    for it in res["items"][:10]:
        print(f"  - [{it['id']}] '{it['title']}' (STT flag set)")
    if len(res["items"]) > 10:
        print(f"  ... and {len(res['items']) - 10} more")
    return 0


def cmd_recompile_html(args) -> int:
    """모든 문서(또는 지정 대상/테마)의 detail_html을 현재 AOT 사전 렌더러로 재컴파일(LLM 호출 없음)."""
    target = getattr(args, "target", None)
    theme_arg = getattr(args, "theme", None)

    s = get_settings()

    # 1. 특정 대상 문서(ID, URL, 공유 URL 등)가 지정된 경우
    if target:
        s_eff, theme = get_effective_settings(args, doc_target=target)
        conn = dbm.connect(s_eff.db_file)
        dbm.init_db(conn)
        try:
            doc_id = target
            from .store.knowledge_base import get_kb_manager

            tm = get_kb_manager(s)
            matches = tm.resolve_document_targets(target=target)
            if matches:
                doc_id = matches[0]["id"]
            else:
                doc = dbm.document_by_id(conn, target)
                if not doc:
                    doc = dbm.document_by_url(conn, target)
                if doc:
                    doc_id = doc["id"]

            count = dbm.recompile_all_detail_html(conn, doc_id=doc_id)
            theme_label = f" (theme: #{theme.id} - {theme.label})" if theme else ""
            if count > 0:
                print(f"AOT HTML compile of one document done: {doc_id}{theme_label}")
                return 0
            else:
                print(f"The document is not found or its detail is empty: {target}", file=sys.stderr)
                return 1
        finally:
            conn.close()

    # 2. 특정 테마가 지정된 경우
    if theme_arg is not None:
        s_eff, theme = get_effective_settings(args)
        if theme:
            print(f"[Theme to examine: #{theme.id} - {theme.label}]")
        conn = dbm.connect(s_eff.db_file)
        dbm.init_db(conn)
        try:
            count = dbm.recompile_all_detail_html(conn)
            print(f"AOT HTML compile done: {count} documents updated")
            return 0
        finally:
            conn.close()

    # 3. 테마 지정 없이 일괄 실행된 경우 (모든 활성 테마 순회)
    from .store.knowledge_base import KnowledgeBaseManager

    try:
        targets = KnowledgeBaseManager(s).active_kb_settings(s)
    except Exception as exc:
        print(f"recompile-html: registry error: {exc}", file=sys.stderr)
        return 1

    total_count = 0
    for theme, theme_settings in targets:
        conn = None
        try:
            conn = dbm.connect(theme_settings.db_file)
            dbm.init_db(conn)
            c = dbm.recompile_all_detail_html(conn)
            total_count += c
            print(f"[Theme #{theme.id} - {theme.label}] AOT HTML compile done: {c} updated")
        except Exception as exc:
            print(f"[{theme.label}] Compile failed: {exc}", file=sys.stderr)
        finally:
            if conn is not None:
                conn.close()
    print(f"AOT HTML compile of all themes done: {total_count} documents updated")
    return 0


def cmd_presentation(args) -> int:
    """Fail closed while presentations are sealed for redesign."""
    import json
    import sys

    msg = "Presentations are temporarily sealed for redesign."
    if getattr(args, "json", False):
        print(json.dumps({"status": "error", "error": msg}, ensure_ascii=False))
    else:
        print(f"[error] {msg}", file=sys.stderr)
    return 4


def cmd_video_reprocess(args) -> int:
    """비디오 문서를 CC 우선 정책과 현재 비디오 예산으로 재수집·재적재한다."""
    import json
    import sys
    from urllib.parse import urlparse

    from .ingest.service import IngestService
    from .store import db as dbm

    s = get_settings()
    svc = IngestService(s)

    target = getattr(args, "target", None)
    doc_id = getattr(args, "doc_id", None)
    apply = getattr(args, "apply", False)
    force = getattr(args, "force", False)
    effort = getattr(args, "effort", None)
    fmt = getattr(args, "format", None)

    do_apply = apply or force

    # target이나 doc_id가 DB에 존재하는지 확인
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    try:
        matched = []
        if target or doc_id:
            matched = dbm.resolve_document_targets(conn, target=target, doc_id=doc_id)
    finally:
        conn.close()

    if matched:
        from .store.video_cache import get_cached_video_file

        for t in matched:
            t_url = t.get("url") or ""
            if t_url:
                c = get_cached_video_file(s.data_dir, t_url, max_age_sec=s.video_cache_ttl_sec)
                if c:
                    print(f"[cache] Document [{t['id']}] has a video cache (kept 3 days): {c.name} ({c.stat().st_size / (1024*1024):.1f}MB, used without a new download)")

        def _on_reprocess_progress(stage: str, detail: str = "") -> None:
            if detail:
                print(f"[{stage}] {detail}")
            else:
                print(f"[{stage}]")

        res = svc.regenerate_components(
            target=target,
            doc_id=doc_id,
            refetch_full=True,
            all_components=True,
            force=do_apply,
            effort=effort,
            format=fmt,
            on_progress=_on_reprocess_progress if do_apply else None,
        )

        if getattr(args, "json", False):
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

        if not do_apply:
            print("[note] This was a Dry-Run.")
            print(f"Documents: {res.get('count', 0)}")
            if res.get("targets"):
                for t in res["targets"]:
                    did = t.get("document_id") or t.get("id", "")
                    print(f"  - [{did}] {t.get('title', '')} ({t.get('url', '')})")
            print("To collect the captions and ingest again, add the option --apply or --force:")
            tgt_args = ["--doc-id", str(doc_id)] if doc_id else ([str(target)] if target else [])
            print(f"  {cli_surface_command('video-reprocess', *tgt_args, '--apply')}")
            return 0

        # 실행 결과 검증: 재수집·지식 생성 오류와 CC/STT 본문 확보 여부 확인
        targets = res.get("targets", [])
        has_errors = False
        conn = dbm.connect(s.db_file)
        try:
            for t in targets:
                did = t.get("document_id") or ""
                doc_row = dbm.get_document(conn, did, kb_id=dbm.ANY_KB)
                if doc_row:
                    stt_err = doc_row.meta.get("stt_error")
                    has_ts = doc_row.meta.get("has_transcript")
                    if not has_ts:
                        has_errors = True
                        if stt_err:
                            print(f"[!] Video STT transcription failed: {stt_err}", file=sys.stderr)
                        else:
                            print(f"[!] Claire could not extract video captions (CC/STT).", file=sys.stderr)
                if t.get("refetch_error"):
                    has_errors = True
                    print(f"[!] Source refetch error: {t['refetch_error']}", file=sys.stderr)
                if t.get("error"):
                    has_errors = True
                    print(f"[!] Knowledge graph error: {t['error']}", file=sys.stderr)
        finally:
            conn.close()

        if has_errors:
            print(f"[!] Video document processing failed: the captions or the knowledge did not change.", file=sys.stderr)
            return 1

        print(f"[✓] Captions collected again and knowledge updated for {res.get('count', 0)} video documents")
        return 0
    else:
        url = target or (args.target if hasattr(args, "target") else None)
        parsed = urlparse(url or "")
        if parsed.scheme in ("http", "https"):
            from .store.video_cache import get_cached_video_file

            c = get_cached_video_file(s.data_dir, url, max_age_sec=s.video_cache_ttl_sec)
            if c:
                print(f"[cache] The target URL has a video cache (kept 3 days): {c.name} ({c.stat().st_size / (1024*1024):.1f}MB, used without a new download)")

            if not do_apply:
                print(f"[note] New video to ingest (Dry-Run): {url}")
                print("To collect the captions and ingest, add the option --apply:")
                print(f"  {cli_surface_command('video-reprocess', str(url), '--apply')}")
                return 0

            print(f"[→] Caption collection of a new video starts (CC first, STT if necessary): {url}")
            report = svc.ingest(url, full_content=True, format=fmt, effort=effort)
            if report.error:
                print(f"[!] Video collection failed: {report.error}", file=sys.stderr)
                return 1
            print(f"[✓] Video collected and ingested: [{report.document_id}] '{report.title}'")
            return 0
        else:
            print(f"[!] The target is not found: target={target}, doc_id={doc_id}", file=sys.stderr)
            return 1


def cmd_backfill_images(args) -> int:
    """본문 이미지가 없는 기존 문서를 재fetch 대상(refresh 큐)으로 등록.

    실제 재fetch·이미지 수집·detail 재생성은 refresh-loop(claire_refresh 컨테이너)가 **며칠에 걸쳐 천천히** 처리한다(quota 부담 분산). 본문 안 바뀐 문서는 그래프 불변.
    """
    from .ingest.service import IngestService

    s = get_settings()
    svc = IngestService(s)
    n = svc.mark_all_for_image_backfill(limit=args.limit)
    print(f"Image backfill queued: {n} (refresh queue). refresh-loop fetches them again slowly.")
    return 0


def cmd_watch(args) -> int:
    """[주기 재확인] 문서 watch(주기 재크롤) 수동 on/off·주기·목록·상태.

    watch 대상은 refresh-loop 가 주기적으로 재fetch → 내용 바뀌면 변경 전 원문을 스냅샷 보존 + 그래프 최신 갱신 + unseen. LLM 자동판단을 사람이 덮어쓸 때 사용."""
    from .store import db as dbm

    s = get_settings()
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    if args.list:
        rows = conn.execute(
            "SELECT id,title,watch_interval,last_watched_at,watch_reason "
            "FROM documents WHERE watch_enabled=1 ORDER BY COALESCE(last_watched_at,0)"
        ).fetchall()
        if not rows:
            print("No watched document")
        for r in rows:
            iv = f"{(r['watch_interval'] or 0) / 86400:.1f} days" if r["watch_interval"] else "default interval"
            print(f"  {r['id']}  interval={iv}  {r['title'] or ''}  [{r['watch_reason'] or ''}]")
        return 0
    raw_target = getattr(args, "document_id", None) or getattr(args, "target", None)
    if not raw_target:
        print("Give a document ID or URL (or --list)", file=sys.stderr)
        return 1
    if args.on and args.off:
        print("You cannot use --on and --off together", file=sys.stderr)
        return 1

    try:
        doc_info = dbm.resolve_single_document_target(conn, raw_target)
    except ValueError as e:
        print(f"[!] {e}", file=sys.stderr)
        return 1

    if not doc_info:
        print(f"Document not found: {raw_target}")
        return 1

    document_id = doc_info["id"]
    enabled = True if args.on else (False if args.off else None)
    interval = float(args.interval_days) * 86400 if args.interval_days else None
    if enabled is None and interval is None:
        r = dbm.get_document_row(conn, document_id, kb_id=dbm.ANY_KB)
        if r is None:
            print(f"Document not found: {raw_target}")
            return 1
        print(f"watch_enabled={r['watch_enabled']} interval={r['watch_interval']} "
              f"last_watched_at={r['last_watched_at']} reason={r['watch_reason']} "
              f"title='{r['title'] or ''}' (id={document_id})")
        return 0
    dbm.set_document_watch(conn, document_id, enabled=enabled,
                           interval=interval, reason="manual")
    print(f"watch set: [{document_id[:12]}] '{doc_info.get('title') or ''}' enabled={enabled} interval_days={args.interval_days}")
    return 0


def cmd_doc_title(args) -> int:
    """문서 제목 갱신 및 MinHash 서명 재계산."""
    s, theme = get_effective_settings(args)
    if theme:
        print(f"[Theme: #{theme.id} - {theme.label}]")
    conn = dbm.connect_existing(s.db_file)
    try:
        raw_target = getattr(args, "document_id", None) or getattr(args, "target", None)
        try:
            doc_info = dbm.resolve_single_document_target(conn, raw_target)
        except ValueError as e:
            print(f"[!] {e}")
            return 1

        if not doc_info:
            print(f"Document not found: {raw_target}")
            return 1

        document_id = doc_info["id"]
        ok = dbm.set_document_title(conn, document_id, args.title, kb_id=dbm.ANY_KB)
        if not ok:
            print(f"Title update failed: {document_id}")
            return 1
        print(f"Title updated: {document_id} → '{args.title}'")
        return 0
    finally:
        conn.close()


def cmd_doc(args) -> int:
    """문서 속성 및 상태 플래그(pin, hide, seen 등) 관리."""
    import json

    from .collaboration import worldview as worldview_mod

    s, theme = get_effective_settings(args)
    conn = dbm.connect_existing(s.db_file)

    target = getattr(args, "target", None)
    if not target:
        if getattr(args, "json", False):
            print(json.dumps({"error": "Target document ID or URL is required"}, ensure_ascii=False))
        else:
            print("[!] Give the document (ID or URL).", file=sys.stderr)
        return 2

    try:
        doc_info = dbm.resolve_single_document_target(conn, target)
        if not doc_info:
            if getattr(args, "json", False):
                print(json.dumps({"error": f"Document not found: {target}"}, ensure_ascii=False))
            else:
                print(f"[!] The target is not found: {target}", file=sys.stderr)
            return 3

        doc_id = doc_info["id"]
        updates = {}

        if getattr(args, "pin", False):
            dbm.set_document_pinned(conn, doc_id, True, kb_id=dbm.ANY_KB)
            updates["pinned"] = True
        elif getattr(args, "unpin", False):
            dbm.set_document_pinned(conn, doc_id, False, kb_id=dbm.ANY_KB)
            updates["pinned"] = False

        if getattr(args, "hide", False):
            dbm.set_document_hidden(conn, doc_id, True, kb_id=dbm.ANY_KB)
            updates["hidden"] = True
        elif getattr(args, "unhide", False):
            dbm.set_document_hidden(conn, doc_id, False, kb_id=dbm.ANY_KB)
            updates["hidden"] = False

        if getattr(args, "seen", False):
            dbm.set_document_seen(conn, doc_id, True, kb_id=dbm.ANY_KB)
            updates["seen"] = True
        elif getattr(args, "unseen", False):
            dbm.set_document_seen(conn, doc_id, False, kb_id=dbm.ANY_KB)
            updates["seen"] = False

        updated_row = dbm.get_document_row(conn, doc_id, kb_id=dbm.ANY_KB)
        # The statements of the document by worldview (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 16): a document has no worldview of its own.
        counts = worldview_mod.document_statement_counts(conn, int(updated_row["kb_id"]), [doc_id])[doc_id] if updated_row else None
        data = {
            "document_id": doc_id,
            "title": updated_row["title"] if updated_row else doc_info.get("title", ""),
            "pinned": bool(updated_row["pinned"]) if updated_row and "pinned" in updated_row.keys() else False,
            "hidden": bool(updated_row["hidden"]) if updated_row and "hidden" in updated_row.keys() else False,
            "seen": bool(updated_row["seen"]) if updated_row and "seen" in updated_row.keys() else False,
            "statement_counts": counts,
            "applied_updates": updates,
        }

        if getattr(args, "json", False):
            print(json.dumps(data, ensure_ascii=False, indent=2))
            return 0

        print(f"claire doc: Document state updated ({doc_id})")
        print("=" * 60)
        print(f"• Title          : {data['title']}")
        print(f"• Pinned         : {'[✓] pinned' if data['pinned'] else 'not pinned'}")
        print(f"• Hidden         : {'[!] hidden' if data['hidden'] else 'visible'}")
        print(f"• Seen           : {'[✓] seen' if data['seen'] else 'not seen'}")
        if counts is not None:
            print(f"• Statements     : real={counts['real']}, fictional={counts['fictional']}, unjudged={counts['unjudged']}")
        print("=" * 60)
        return 0
    finally:
        conn.close()


def cmd_share(args) -> int:
    """문서의 외부 공개용 익명 공유 링크 및 토큰 발급."""
    import json
    s, theme = get_effective_settings(args)
    conn = dbm.connect_existing(s.db_file)

    target = getattr(args, "target", None)
    if not target:
        if getattr(args, "json", False):
            print(json.dumps({"error": "Target document ID or URL is required"}, ensure_ascii=False))
        else:
            print("[!] Give the document to share (ID or URL).", file=sys.stderr)
        return 2

    try:
        doc_info = dbm.resolve_single_document_target(conn, target)
        if not doc_info:
            if getattr(args, "json", False):
                print(json.dumps({"error": f"Document not found: {target}"}, ensure_ascii=False))
            else:
                print(f"[!] The target is not found: {target}", file=sys.stderr)
            return 3

        doc_id = doc_info["id"]
        token = dbm.create_doc_share(conn, doc_id)
        base_url = s.public_url.rstrip("/") if s.public_url else "http://localhost:8000"
        share_url = f"{base_url}/silvercord/{token}"

        data = {
            "document_id": doc_id,
            "title": doc_info.get("title", ""),
            "share_token": token,
            "share_url": share_url,
        }
        if getattr(args, "json", False):
            print(json.dumps(data, ensure_ascii=False, indent=2))
            return 0

        print("claire share: The share link of the document is ready")
        print("=" * 60)
        print(f"• Title       : {data['title']}")
        print(f"• Document    : {doc_id}")
        print(f"• Share token : {token}")
        print(f"• Share URL   : {share_url}")
        print("=" * 60)
        return 0
    finally:
        conn.close()


def cmd_server(args) -> int:
    """Do the server readiness checks and print the report. The exit code is 0 only when all checks pass.

    ``--network`` does the network-mode checks G1 to G9. ``--federation`` does the federation checks GF1 to GF20 (Fedify sidecar design Section 12, KNOWLEDGE_FEDERATION_DESIGN.md Section 14.1, FEDERATION_GO_LIVE_DESIGN.md). The admin API uses the same check functions.
    """
    import json
    import sqlite3

    from .store import db as dbm

    s = get_settings()
    try:
        conn = dbm.connect_existing(s.db_file, readonly=True)
    except sqlite3.Error as e:
        print(f"server check: cannot open the database: {e}", file=sys.stderr)
        return 1
    try:
        if getattr(args, "federation", False):
            from .accounts import federation_readiness

            check = "federation"
            report = federation_readiness.check_federation_readiness(conn, s)
        else:
            from .accounts import readiness

            check = "network"
            report = readiness.check_readiness(conn, s)
    finally:
        conn.close()

    result = {"check": check, **report.to_dict()}
    if getattr(args, "json", False):
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        for item in report.items:
            print(f"{item.id} {'PASS' if item.passed else 'FAIL'} {item.name}: {item.detail}")
        print(f"{check} readiness: {'PASS' if report.passed else 'FAIL'}")
    return 0 if report.passed else 1


def _cmd_federation_prune(args) -> int:
    """The retention run and the media cleanup of the federation client (FEDERATION_REMOTE_READING_DESIGN.md Section 9.1 rule 6 and Section 10 rules 2 and 4): delete the timeline items that are older than the retention (not starred, not ingested), then the media cache entries without an access in ``media_evict_days`` and the entries that no timeline item uses. The ``api`` process does the same one time each day."""
    import asyncio
    import json
    import sqlite3

    from .federation import media_proxy
    from .store import client_db
    from .store import federation_media

    s = get_settings()
    client_file = client_db.client_db_path(s.db_file)
    if not s.db_file.is_file() or not client_file.is_file():
        print("federation prune: no client database. There is nothing to delete.", file=sys.stderr)
        return 1
    try:
        # The retention run comes first: with --apply the media cleanup then also deletes the media of the items that went.
        retention = media_proxy.run_retention(s, apply=bool(args.apply))
        if args.apply:
            result = asyncio.run(media_proxy.cleanup_proxy(s).evict())
        else:
            import time

            from .store import db as dbm
            from .store import federation_client as client_store

            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                evict_days = int(client_store.get_reading_settings(conn)["media_evict_days"])
            finally:
                conn.close()
            client = client_db.connect_client_existing(client_file, readonly=True)
            try:
                old = set(federation_media.evictable_hashes(client, before=time.time() - evict_days * 86400.0))
                orphans = set(federation_media.orphan_hashes(client)) - old
            finally:
                client.close()
            result = {"evict_days": evict_days, "evicted": len(old), "orphans": len(orphans)}
    except sqlite3.Error as e:
        print(f"federation prune: cannot read the database: {e}", file=sys.stderr)
        return 1
    result = {"applied": bool(args.apply), **retention, **result}
    if getattr(args, "json", False):
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif args.apply:
        print(f"federation prune: {result['expired_items']} timeline item(s) older than the retention deleted (server value: {result['retention_days']} day(s)).")
        print(f"federation prune: {result['evicted']} media entry(ies) without an access in {result['evict_days']} day(s) and {result['orphans']} media entry(ies) without an item deleted.")
    else:
        print(f"federation prune: {result['expired_items']} timeline item(s) are older than the retention (server value: {result['retention_days']} day(s)).")
        print(f"federation prune: {result['evicted']} media entry(ies) had no access in {result['evict_days']} day(s), and {result['orphans']} media entry(ies) have no item. Use --apply to delete them.")
    return 0


def cmd_federation(args) -> int:
    """Recovery for a lost sidecar database (Fedify sidecar design Section 9.4): set the tasks that the sidecar took in the last hours to ``pending`` again.

    The deliveries that were in the queue of the sidecar are lost with its database. A second handoff makes the same activities with the same IDs, so a remote server that has an activity makes no second object. Without ``--apply`` the command only counts the tasks.
    """
    import json
    import sqlite3
    import time

    from .store import db as dbm
    from .store import federation as federation_store

    if getattr(args, "federation_action", None) == "prune":
        return _cmd_federation_prune(args)
    hours = float(args.max_age_hours)
    if not 0 < hours <= 24 * 30:
        print("federation requeue: --max-age-hours must be more than 0 and not more than 720", file=sys.stderr)
        return 2
    s = get_settings()
    since = time.time() - hours * 3600
    try:
        conn = dbm.connect_existing(s.db_file, readonly=not args.apply)
    except sqlite3.Error as e:
        print(f"federation requeue: cannot open the database: {e}", file=sys.stderr)
        return 1
    try:
        if args.apply:
            count = federation_store.requeue_handed_off_tasks(conn, since=since)
            conn.commit()
        else:
            count = int(conn.execute("SELECT COUNT(*) FROM federation_outbox WHERE status='handed_off' AND handed_off_at >= ?", (since,)).fetchone()[0])
    finally:
        conn.close()
    result = {"applied": bool(args.apply), "max_age_hours": hours, "tasks": count}
    if getattr(args, "json", False):
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif args.apply:
        print(f"federation requeue: {count} task(s) set to pending. The sidecar sends them again at its next poll.")
    else:
        print(f"federation requeue: {count} task(s) were handed off in the last {hours:g} hour(s). Use --apply to set them to pending.")
    return 0


def cmd_feeds(args) -> int:
    """Poll account feeds now (FEDERATION_REMOTE_READING_DESIGN.md Section 1.3 rule 7, unit FP4-F1).

    Without ``--force`` the command polls the feeds that are due, as the scheduler of the ``api`` process does. ``--force`` polls the selected feeds also when they are not due or are in backoff. ``--account`` and ``--feed`` select the feeds.
    """
    import json
    import sqlite3
    import time

    from .feeds import poller
    from .feeds.fetch import FeedFetcher
    from .store import client_db
    from .store import feeds as feeds_store

    s = get_settings()
    now = time.time()
    fetcher = FeedFetcher.from_settings(s)
    client_file = client_db.client_db_path(s.db_file)
    # The feeds are in client.db (DATA_STORE_LAYOUT_DESIGN.md, RD27). Open it once with the migration, as the api process does at start.
    client_db.connect_client_db(client_file).close()
    try:
        if args.force or args.feed is not None:
            conn = client_db.connect_client_existing(client_file, readonly=True)
            try:
                if args.feed is not None:
                    row = conn.execute("SELECT account_id FROM feed_subscriptions WHERE id=?", (args.feed,)).fetchone()
                    feeds = [] if row is None or (args.account is not None and int(row[0]) != args.account) else feeds_store.account_feeds_for_poll(conn, int(row[0]), limit=1, feed_id=args.feed)
                    if not feeds:
                        print(f"feeds poll: feed {args.feed} not found", file=sys.stderr)
                        return 1
                    if not args.force:
                        feeds = [f for f in feeds if f["next_poll_at"] is None or float(f["next_poll_at"]) <= now]
                elif args.account is not None:
                    feeds = feeds_store.account_feeds_for_poll(conn, args.account, limit=args.limit)
                else:
                    feeds = [dict(r) for r in conn.execute("SELECT * FROM feed_subscriptions ORDER BY COALESCE(last_polled_at, 0), id LIMIT ?", (args.limit,)).fetchall()]
            finally:
                conn.close()
            outcomes = poller.poll_feeds(client_file, feeds, fetcher=fetcher, now=now)
        else:
            outcomes = poller.poll_due(client_file, claire_db_file=s.db_file, fetcher=fetcher, now=now, limit=args.limit, account_id=args.account)
    except sqlite3.Error as e:
        print(f"feeds poll: database error: {e}", file=sys.stderr)
        return 1
    result = {"polled": len(outcomes), "added": sum(o.added for o in outcomes), "errors": sum(1 for o in outcomes if o.result == "error"), "outcomes": [o.to_dict() for o in outcomes]}
    if getattr(args, "json", False):
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        for o in outcomes:
            detail = f"+{o.added} new, {o.updated} changed" if o.result == "updated" else (o.error or "")
            print(f"feed {o.feed_id}: {o.result} {detail}".rstrip())
        print(f"feeds poll: {result['polled']} feed(s), {result['added']} new item(s), {result['errors']} error(s)")
    return 0


def cmd_doc_merge(args: Any) -> int:
    """List document merge candidates, run sweeps, and list proposals or merges (read-only/sweep only; no verdicts or splits)."""
    import importlib

    from .store import document_merge as dm_store

    s, theme = get_effective_settings(args)
    action = str(args.dm_action)
    as_json = bool(getattr(args, "json", False))
    dry_run = bool(getattr(args, "dry_run", False))
    detect_flag = bool(getattr(args, "detect", False))
    needs_write = (action == "candidates" and detect_flag) or (action == "sweep" and not dry_run)

    if not needs_write and not s.db_file.is_file():
        raise RuntimeError(f"Database not found: {s.db_file}")

    conn = dbm.connect(s.db_file) if needs_write else dbm.connect_existing(s.db_file, readonly=True)
    try:
        if needs_write and not s.db_file.is_file():
            dbm.init_db(conn)
        else:
            dbm.require_current_schema(conn)

        kb_ids: list[int] | None = [int(theme.id)] if theme is not None else None

        if action == "candidates":
            limit = int(getattr(args, "limit", 50))
            if limit < 0:
                raise ValueError("--limit must be 0 or greater")
            status_val = getattr(args, "status", "open")
            status_filter = None if status_val == "all" else status_val
            detected_report: list[dict[str, Any]] | None = None
            if detect_flag:
                try:
                    dm_ext = importlib.import_module("claire.extract.document_merge")
                except ModuleNotFoundError as exc:
                    raise RuntimeError("Document merge candidate detector is not available") from exc
                target_kbs = kb_ids if kb_ids is not None else [int(r[0]) for r in conn.execute("SELECT id FROM knowledge_bases ORDER BY id").fetchall()]
                detected_report = []
                for kid in target_kbs:
                    res = dm_ext.detect_candidates_for_kb(conn, kid)
                    detected_report.append(res.to_dict() if hasattr(res, "to_dict") else {"kb_id": kid, "created": len(res.created), "skipped": res.skipped})
                conn.commit()
            if kb_ids is not None:
                rows: list[dict[str, Any]] = []
                for kid in kb_ids:
                    rows.extend(dm_store.list_candidates(conn, kb_id=kid, status=status_filter, limit=limit or None))
            else:
                rows = dm_store.list_candidates(conn, kb_id=None, status=status_filter, limit=limit or None)
            if limit > 0:
                rows = rows[:limit]
            payload: dict[str, Any] = {"kb_ids": kb_ids, "status": status_val, "candidates": rows}
            if detected_report is not None:
                payload["detected"] = detected_report
            if as_json:
                print(json.dumps(payload, ensure_ascii=False))
            else:
                print(f"Document merge candidates: {len(rows)} ({status_val}).")
                for c in rows:
                    print(f"  #{c['id']} kb={c['kb_id']} status={c['status']} members={len(c['member_ids'])}")
            return 0

        if action == "sweep":
            limit_arg = getattr(args, "limit", None)
            if limit_arg is not None and int(limit_arg) < 1:
                raise ValueError("--limit must be 1 or more")
            sweep_mod: Any | None = None
            try:
                sweep_mod = importlib.import_module("claire.extract.document_merge_sweep")
            except ModuleNotFoundError as exc:
                if exc.name not in ("claire.extract.document_merge_sweep", "claire.extract.document_merge"):
                    raise
            if sweep_mod is None:
                if not dry_run:
                    raise RuntimeError("Document merge sweep engine is not available")
                target_kbs = kb_ids if kb_ids is not None else [int(r[0]) for r in conn.execute("SELECT id FROM knowledge_bases ORDER BY id").fetchall()]
                open_count = sum(len(dm_store.list_candidates(conn, kb_id=kid, open_only=True)) for kid in target_kbs)
                est_calls = min(open_count, int(limit_arg)) if limit_arg is not None else open_count
                payload = {
                    "trigger": "cli",
                    "kb_ids": kb_ids,
                    "dry_run": True,
                    "open_candidates": open_count,
                    "estimated_calls": est_calls,
                    "model_calls": 0,
                }
            else:
                if dry_run:
                    res = sweep_mod.run_sweep(
                        conn,
                        trigger="cli",
                        kb_ids=kb_ids,
                        limit=limit_arg,
                        data_dir=getattr(s, "data_dir", None),
                        dry_run=True,
                    )
                else:
                    from .extract.provider import get_provider

                    provider = get_provider(s)
                    res = sweep_mod.run_sweep(
                        conn,
                        trigger="cli",
                        kb_ids=kb_ids,
                        provider=provider,
                        limit=limit_arg,
                        data_dir=getattr(s, "data_dir", None),
                        dry_run=False,
                    )
                payload = res.to_dict() if hasattr(res, "to_dict") else dict(res)
            if as_json:
                print(json.dumps(payload, ensure_ascii=False))
            else:
                if dry_run:
                    print(f"[dry-run] Document merge sweep: open_candidates={payload.get('open_candidates', 0)}, estimated_calls={payload.get('estimated_calls', 0)}")
                else:
                    print(f"Document merge sweep complete: evaluated={payload.get('evaluated', 0)}, proposals_created={payload.get('proposals_created', 0)}, model_calls={payload.get('model_calls', 0)}")
            return 0

        if action == "proposals":
            limit = int(getattr(args, "limit", 50))
            if limit < 0:
                raise ValueError("--limit must be 0 or greater")
            status_val = getattr(args, "status", None)
            kind_val = getattr(args, "kind", None)
            if kb_ids is not None:
                rows = []
                for kid in kb_ids:
                    rows.extend(dm_store.list_proposals(conn, kb_id=kid, status=status_val, kind=kind_val, limit=limit or None))
                rows.sort(key=lambda r: (float(r["created_at"]), int(r["id"])), reverse=True)
            else:
                rows = dm_store.list_proposals(conn, kb_id=None, status=status_val, kind=kind_val, limit=limit or None)
            if limit > 0:
                rows = rows[:limit]
            payload = {"kb_ids": kb_ids, "status": status_val, "kind": kind_val, "proposals": rows}
            if as_json:
                print(json.dumps(payload, ensure_ascii=False))
            else:
                print(f"Document merge proposals: {len(rows)}.")
                for p in rows:
                    print(f"  #{p['id']} kb={p['kb_id']} kind={p['kind']} status={p['status']} members={len(p['member_ids'])}")
            return 0

        if action == "merges":
            limit = int(getattr(args, "limit", 50))
            if limit < 0:
                raise ValueError("--limit must be 0 or greater")
            state_val = getattr(args, "state", None)
            open_only = True if state_val == "open" else (False if state_val == "split" else None)
            if kb_ids is not None:
                rows = []
                for kid in kb_ids:
                    rows.extend(dm_store.list_merges(conn, kb_id=kid, open_only=open_only, limit=limit or None))
                rows.sort(key=lambda r: (float(r["applied_at"]), int(r["id"])), reverse=True)
            else:
                rows = dm_store.list_merges(conn, kb_id=None, open_only=open_only, limit=limit or None)
            if limit > 0:
                rows = rows[:limit]
            payload = {"kb_ids": kb_ids, "state": state_val, "merges": rows}
            if as_json:
                print(json.dumps(payload, ensure_ascii=False))
            else:
                print(f"Document merges: {len(rows)}.")
                for m in rows:
                    state = "open" if m["split_at"] is None else f"split ({m['split_reason']})"
                    print(f"  #{m['id']} kb={m['kb_id']} kind={m['kind']} state={state} members={len(m['members'])}")
            return 0
    finally:
        conn.close()

    raise ValueError(f"Unknown doc-merge action: {action}")


def cmd_recanonicalize(args) -> int:
    """Recompute canonical_url for existing documents (default: dry-run, --apply to update)."""
    from .ingest.service import IngestService

    s, theme = get_effective_settings(args)
    if theme:
        print(f"[Theme: #{theme.id} - {theme.label}]")
    svc = IngestService(s)
    apply = getattr(args, "apply", False) and not getattr(args, "dry_run", False)
    out = svc.recanonicalize_documents(apply=apply)
    apply_hint = cli_surface_command("recanonicalize", "--apply", apply=True)
    mode = "recalculated" if apply else f"planned changes (dry-run; use `{apply_hint}` to run)"
    print(f"{mode}: documents {out['docs']} · changed {out['changed']}")
    for sm in out["samples"]:
        print(f"    {sm['id']}  {sm['from']}  →  {sm['to']}")
    return 0


def cmd_search(args) -> int:
    from .extract.provider import get_provider
    from .retrieval.query import search
    from .store.vectors import make_vector_store

    s, theme = get_effective_settings(args)
    if theme:
        print(f"[Theme to search: #{theme.id} - {theme.label}]")
    kb_id = theme.id if theme else getattr(s, "kb_id", 0)
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    provider = get_provider(s)
    vstore = make_vector_store(conn, "brute", kb_id=kb_id)
    result = search(conn, vstore, provider, args.query,
                    limit=args.limit, summarize=not args.no_summary, kb_id=kb_id)
    if result.answer:
        print(result.answer)
        print()
    if not result.hits:
        print("(no matches)")
    for h in result.hits:
        obs = h.entity.observations[0][:70] if h.entity.observations else ""
        via = "+".join(h.via)
        print(f"- [{h.entity.type}] {h.entity.name}  ({via})  {obs}")
    conn.close()
    return 0


def cmd_telemetry(args) -> int:
    """프로바이더 텔레메트리 및 Google 정책 차단 진단 데이터 조회."""
    import json
    from .core.timefmt import utc_text
    from .store.telemetry import (
        prune_old_telemetry,
        query_telemetry,
        telemetry_summary_stats,
    )

    s = get_settings()
    data_dir = s.data_dir

    if getattr(args, "prune", None) is not None:
        deleted = prune_old_telemetry(data_dir, retention_days=args.prune)
        print(f"claire telemetry: {deleted} telemetry records older than {args.prune} days are deleted.")
        return 0

    if getattr(args, "stats", False):
        stats = telemetry_summary_stats(data_dir)
        if getattr(args, "json", False):
            print(json.dumps(stats, ensure_ascii=False, indent=2))
            return 0
        print("=" * 65)
        print("claire: [Provider telemetry statistics]")
        print("=" * 65)
        print(f"• Calls          : {stats['total_calls']}")
        print(f"• Successful     : {stats['success_calls']} (success rate: {stats['success_rate']*100:.1f}%)")
        print(f"• Failed or empty: {stats['failed_calls']}")
        print("\n[By status]")
        for k, v in stats.get("by_status", {}).items():
            print(f"  - {k:<15}: {v:>4}")
        print("\n[By Google block or diagnosis reason]")
        for k, v in stats.get("by_block_reason", {}).items():
            print(f"  - {k:<15}: {v:>4}")
        print("\n[By summary quality result]")
        for k, v in stats.get("by_verdict", {}).items():
            print(f"  - {k:<15}: {v:>4}")
        print("=" * 65)
        return 0

    records = query_telemetry(
        data_dir,
        limit=args.limit,
        failed_only=getattr(args, "failed", False),
        document_id=getattr(args, "doc", None),
        provider=getattr(args, "provider", None),
    )

    if getattr(args, "json", False):
        print(json.dumps(records, ensure_ascii=False, indent=2))
        return 0

    if not records:
        print("No telemetry record.")
        return 0

    print("=" * 110)
    print(f"{'Time (UTC)':<24} | {'Provider':<11} | {'Call kind':<16} | {'Status':<10} | {'Block reason':<15} | {'Quality':<12} | {'Delay(ms)':<8}")
    print("-" * 110)
    for r in records:
        ts_str = utc_text(r["timestamp"])
        prov = str(r["provider"] or "")[:11]
        ctype = str(r["call_type"] or "")[:16]
        st = str(r["status"] or "")[:10]
        reason = str(r["google_block_reason"] or "NONE")[:15]
        verdict = str(r["summary_verdict"] or "N/A")[:12]
        dur = f"{r['duration_ms']}ms" if r["duration_ms"] is not None else "-"
        print(f"{ts_str:<24} | {prov:<11} | {ctype:<16} | {st:<10} | {reason:<15} | {verdict:<12} | {dur:<8}")
        if r.get("error_message"):
            print(f"  ↳ [ERROR] {r['error_message'][:120]}")
    print("=" * 110)
    return 0


def cmd_support_bundle(args) -> int:
    """근본 원인 분석 및 트러블슈팅을 위한 Support Bundle 생성 및 관리."""
    import json
    import sys
    import time

    from .core.timefmt import utc_text
    from .ops.status import duration_english
    from .ops.support_bundle import (
        DEFAULT_SUPPORT_BUNDLE_DAYS,
        create_support_bundle,
        list_active_support_bundles,
        purge_expired_bundles,
        validate_bundle_days,
    )

    s = get_settings()
    data_dir = s.data_dir

    if getattr(args, "purge", False):
        purged = purge_expired_bundles(data_dir)
        print(f"claire support-bundle: {purged} expired bundles (older than 6 hours) are deleted.")
        return 0

    if getattr(args, "list", False):
        bundles = list_active_support_bundles(data_dir)
        if getattr(args, "json", False):
            print(json.dumps(bundles, ensure_ascii=False, indent=2))
            return 0
        if not bundles:
            print("No support bundle is active now.")
            return 0
        now = time.time()
        print("=" * 105)
        print(f"{'Bundle ID':<26} | {'Created (UTC)':<24} | {'Expires (UTC)':<24} | {'Size(KB)':<9} | {'Period'}")
        print("-" * 105)
        for b in bundles:
            created_str = utc_text(b["created_at"])
            expires_str = utc_text(b["expires_at"])
            size_kb = f"{b['size_bytes'] / 1024:.1f}"
            days = f"{b['days_covered']} days"
            print(f"{b['bundle_id']:<26} | {created_str:<24} | {expires_str:<24} | {size_kb:>9} | {days}")
            remaining = float(b["expires_at"]) - now
            print(f"  ↳ Token: {b['token']} · expires in {duration_english(remaining)}" if remaining > 0 else f"  ↳ Token: {b['token']} · expired")
        print("=" * 105)
        return 0

    days = getattr(args, "days", DEFAULT_SUPPORT_BUNDLE_DAYS)
    target = getattr(args, "target", None)

    max_ret = getattr(s, "telemetry_retention_days", 30)
    try:
        validate_bundle_days(days, max_ret)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    try:
        info = create_support_bundle(
            s,
            days=days,
            target=target,
            request_context={"channel": "cli"},
        )
    except Exception as exc:
        print(f"Support bundle could not be made: {exc}", file=sys.stderr)
        return 1

    if getattr(args, "json", False):
        print(json.dumps(info.to_dict(), ensure_ascii=False, indent=2))
        return 0

    print("=" * 70)
    print("claire: [Support bundle is ready]")
    print("=" * 70)
    print(f"• Bundle ID       : {info.bundle_id}")
    print(f"• Archive path    : {info.filepath}")
    print(f"• File size       : {info.size_bytes / 1024:.1f} KB (zstd)")
    print(f"• Period          : last {info.days_covered} days")
    if info.target_doc_id:
        print(f"• Target document : {info.target_doc_id} (matched by: {info.target_matched_by})")
    elif info.target_resolution_status:
        print(f"• Target status   : {info.target_resolution_status}")
    print(f"• Expires         : deleted automatically after 6 hours ({utc_text(info.expires_at)})")
    print(f"• Download link   : {info.download_url}")
    print("=" * 70)
    return 0


def _latency_ms(value: Any) -> str:
    """A time of the request latency table: one decimal place, or ``-`` when there is no value."""
    return "-" if value is None else f"{float(value):.1f}"


def cmd_security_audit(args) -> int:
    """Run read-only security posture checks and access-log anomaly detection."""
    from .ops.security_audit import run_security_audit

    hours = int(args.hours)
    if hours < 1:
        print(f"Error: hours must be at least 1 (got {hours})", file=sys.stderr)
        return 2

    s = get_settings()
    report = run_security_audit(s, hours=hours)

    if getattr(args, "notify", False) and report["status"] in ("warn", "alert"):
        from .ops.notify import notify_owner

        lines = [
            f"[Claire Security Audit] status={report['status']} (last {hours}h)",
            f"posture_findings={report['summary']['posture_findings']} log_anomalies={report['summary']['log_anomalies']}",
        ]
        for finding in report["posture"]["findings"][:5]:
            lines.append(f"- [{finding['severity']}] {finding['id']}: {finding['message']}")
        for anomaly in report["log_anomalies"]["anomalies"][:5]:
            lines.append(f"- [{anomaly['severity']}] {anomaly['kind']} client={anomaly['client_group']} count={anomaly['count']}")
        notify_owner(s.telegram_bot_token, s.notify_chat_id, "\n".join(lines))

    if getattr(args, "json", False):
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("=" * 80)
        print(f"claire: [Security Audit] status={report['status']} (last {hours}h)")
        print("=" * 80)
        print(f"• Posture findings : {report['summary']['posture_findings']}")
        for finding in report["posture"]["findings"]:
            print(f"  - [{finding['severity']}] {finding['id']}: {finding['message']}")
        print(f"• Access-log state : {report['log_anomalies']['state']} (anomalies: {report['summary']['log_anomalies']})")
        for anomaly in report["log_anomalies"]["anomalies"]:
            print(f"  - [{anomaly['severity']}] {anomaly['kind']} client={anomaly['client_group']} count={anomaly['count']} peak={anomaly['peak_at']}")
        if report["recommendations"]:
            print("• Recommendations  :")
            for rec in report["recommendations"]:
                print(f"  - {rec}")

    if getattr(args, "fail_on_alert", False) and report["status"] == "alert":
        return 1
    return 0


def cmd_request_latency(args) -> int:
    """Print the summary of the HTTP response times from the API access log (docs/implementation/TELEMETRY.md Section 3.9)."""
    import time

    from .ops.request_latency import collect_request_latency, latest_api_start_at

    days = args.days
    budget_ms = float(args.budget_ms)
    if days < 1:
        print(f"Error: days must be at least 1 (got {days})", file=sys.stderr)
        return 2
    if budget_ms <= 0:
        print(f"Error: budget-ms must be more than 0 (got {args.budget_ms})", file=sys.stderr)
        return 2

    s = get_settings()
    report = collect_request_latency(
        s.log_dir,
        cutoff_timestamp=time.time() - days * 86400.0,
        budget_ms=budget_ms,
        since_restart_at=latest_api_start_at(s.log_dir),
    )

    if report["state"] == "absent":
        if report["reason"] == "log_dir_not_set":
            message, code = "CLAIRE_LOG_DIR is not set. The server writes no log file, thus there are no response times to read.", 2
        else:
            message, code = f"The log directory {s.log_dir} has no file claire/api.log. The API service did not write a log file there.", 1
        if getattr(args, "json", False):
            print(json.dumps({**report, "error": message}, ensure_ascii=False, indent=2))
        print(f"claire request-latency: {message}", file=sys.stderr)
        return code

    if getattr(args, "json", False):
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    period = report["period"]
    requests = report["requests"]
    excl_health = report.get("requests_excl_health")
    recent_24h = report.get("recent_24h")
    since_restart = report.get("since_restart")
    by_day = report.get("by_day") or []
    bursts = report["bursts"]
    interactions = report["interactions"]
    files = report["files"]
    width = 118
    print("=" * width)
    print("claire: [Request and interaction times]")
    print("=" * width)
    print(f"• Period       : last {days} days, records from {period['from'] or '-'} to {period['to'] or '-'}")
    print(f"• Log lines    : {period['access_lines']} requests, {period['interaction_lines']} interactions (files: {', '.join(files['read']) or 'none'})")
    if files["compressed_not_read"]:
        print(f"• Not read     : {', '.join(files['compressed_not_read'])} (a .gz file is not read)")
    if files["unreadable"]:
        print(f"• Read failed  : {', '.join(files['unreadable'])}")
    print(f"• Budget       : {report['budget_ms']:.1f} ms")
    print(f"• Requests     : {requests['count']}, over budget {requests['over_budget']}, p50 {_latency_ms(requests['p50_ms'])} ms, p95 {_latency_ms(requests['p95_ms'])} ms, p99 {_latency_ms(requests['p99_ms'])} ms, max {_latency_ms(requests['max_ms'])} ms")
    if excl_health is not None:
        print(f"• Excl. health : {excl_health['count']}, over budget {excl_health['over_budget']}, p50 {_latency_ms(excl_health['p50_ms'])} ms, p95 {_latency_ms(excl_health['p95_ms'])} ms, p99 {_latency_ms(excl_health['p99_ms'])} ms, max {_latency_ms(excl_health['max_ms'])} ms")
    if recent_24h is not None:
        r24 = recent_24h["requests"]
        r24_excl = recent_24h.get("requests_excl_health")
        excl_note = f", excl. health p50 {_latency_ms(r24_excl['p50_ms'])} ms" if r24_excl is not None else ""
        i24 = recent_24h["interactions"]
        print(f"• Last 24h     : {r24['count']} requests, over budget {r24['over_budget']}, p50 {_latency_ms(r24['p50_ms'])} ms, p95 {_latency_ms(r24['p95_ms'])} ms, max {_latency_ms(r24['max_ms'])} ms{excl_note}; {i24['count']} interactions (over {i24['over_budget']})")
    if since_restart is not None:
        rs_req = since_restart["requests"]
        print(f"• Since restart: {rs_req['count']} requests since {since_restart.get('started_at') or '-'}, over budget {rs_req['over_budget']}, p50 {_latency_ms(rs_req['p50_ms'])} ms, p95 {_latency_ms(rs_req['p95_ms'])} ms, max {_latency_ms(rs_req['max_ms'])} ms")
    burst_walls = f", wall time p50 {_latency_ms(bursts['wall_ms']['p50_ms'])} ms, p95 {_latency_ms(bursts['wall_ms']['p95_ms'])} ms, max {_latency_ms(bursts['wall_ms']['max_ms'])} ms" if bursts["count"] else ""
    print(f"• Bursts       : {bursts['count']} with {bursts['min_requests']} or more requests{burst_walls}")
    print(f"• Interactions : {interactions['count']}, over budget {interactions['over_budget']}, first visible change over budget {interactions['ack_over_budget']}")

    if by_day:
        print("\n[Daily trend]")
        print(f"{'Date':<10} | {'Requests':>8} | {'Over':>6} | {'p50(ms)':>9} | {'p95(ms)':>9} | {'p99(ms)':>9} | {'max(ms)':>9} | {'Excl.p50':>9} | {'Interact':>8} | {'Int.Over':>8}")
        print("-" * width)
        for day in by_day:
            d_req = day["requests"]
            d_excl = day.get("requests_excl_health") or {}
            d_int = day["interactions"]
            print(f"{day['date']:<10} | {d_req['count']:>8} | {d_req['over_budget']:>6} | {_latency_ms(d_req['p50_ms']):>9} | {_latency_ms(d_req['p95_ms']):>9} | {_latency_ms(d_req['p99_ms']):>9} | {_latency_ms(d_req['max_ms']):>9} | {_latency_ms(d_excl.get('p50_ms')):>9} | {d_int['count']:>8} | {d_int['over_budget']:>8}")

    over_routes = [item for item in report["routes"] if item["over_budget"] > 0]
    if over_routes:
        print("\n[Routes with requests over budget]")
    else:
        print("\n[No request is over budget. The 15 routes with the highest p95]")
    route_rows = over_routes or report["routes"][:15]
    if route_rows:
        print(f"{'Method':<7} | {'Route':<60} | {'Count':>7} | {'Over':>6} | {'p50(ms)':>9} | {'p95(ms)':>9} | {'max(ms)':>9}")
        print("-" * width)
        for item in route_rows:
            print(f"{item['method']:<7} | {item['route']:<60} | {item['count']:>7} | {item['over_budget']:>6} | {_latency_ms(item['p50_ms']):>9} | {_latency_ms(item['p95_ms']):>9} | {_latency_ms(item['max_ms']):>9}")
    else:
        print("(no request)")
    if over_routes and report["routes_omitted"]:
        print(f"({report['routes_omitted']} more routes are not in the summary.)")

    print("\n[Routes that occur more than one time in one burst]")
    if bursts["repeated_routes"]:
        print(f"{'Method':<7} | {'Route':<60} | {'Bursts':>7} | {'Highest count in one burst':>26}")
        print("-" * width)
        for item in bursts["repeated_routes"]:
            print(f"{item['method']:<7} | {item['route']:<60} | {item['bursts']:>7} | {item['max_count']:>26}")
    else:
        print("(none)")

    print("\n[Controls with interactions over budget]")
    over_controls = [item for item in interactions["controls"] if item["over_budget"] > 0]
    if over_controls:
        print(f"{'Kind':<10} | {'Page':<28} | {'Control':<28} | {'Count':>5} | {'Over':>4} | {'p95(ms)':>8} | {'ack p95':>8} | Slowest request")
        print("-" * width)
        for item in over_controls:
            print(f"{item['kind']:<10} | {item['page']:<28} | {item['control']:<28} | {item['count']:>5} | {item['over_budget']:>4} | {_latency_ms(item['p95_ms']):>8} | {_latency_ms(item['ack_p95_ms']):>8} | {item['slowest_request'] or '-'}")
    else:
        print("(none)")
    print("=" * width)
    return 0


def cmd_health(args) -> int:

    """시스템 건강 상태를 JSON 으로 출력. degraded(주의 필요) 또는 db 실패 시 비0 종료."""
    import json

    from .extract.provider import get_provider
    from .ops.health import health_report

    s = get_settings()
    rep = health_report(s, get_provider(s).name)
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 0 if rep["ok"] and not rep.get("degraded") else 1


def cmd_liveness(_args) -> int:
    """DB 접근과 현재 스키마만 확인하는 경량 상태를 출력한다."""
    import json

    from .ops.health import liveness_report

    s = get_settings()
    rep = liveness_report(s)
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 0 if rep["ok"] else 1


def _migrate_plugin_store(s) -> int:
    """First start of the plugin store (docs/implementation/INGESTION.md §2.2). The operator does nothing."""
    from .plugin_host.service import start_store

    try:
        count = start_store(s)
    except Exception as e:  # noqa: BLE001
        print(f"migrate: plugin store error: {e}", file=sys.stderr)
        return 1
    if count is not None:
        print(f"plugin store started: {count} project plugins enabled")
    return 0


def cmd_migrate(_args) -> int:
    """DB 스키마를 명시적으로 초기화/업그레이드하고 버전을 검증한다."""
    from .accounts import new_server
    from .ops.health import _group_targets_by_db_path, require_current_schema

    s = get_settings()
    # A run that makes the database makes a new server. A new server starts in network mode (owner decision 2026-12-07, accounts.new_server); a database that is there keeps its mode.
    is_new_server = not Path(s.db_file).exists()
    if is_new_server:
        requirement_error = new_server.new_server_requirement_error(s)
        if requirement_error is not None:
            print(f"migrate: {requirement_error}", file=sys.stderr)
            return 1
    # auth.db(설계 §13.3)는 테마와 무관하게 서버에 하나다. 새 서비스가 요청을 받기 전에 만든다(E3).
    from .store import auth_db

    auth_conn = None
    try:
        auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(s.data_dir))
    except Exception as e:  # noqa: BLE001
        print(f"migrate: auth.db error: {e}", file=sys.stderr)
        return 1
    finally:
        if auth_conn is not None:
            auth_conn.close()
    print(f"auth_db schema_version={auth_db.AUTH_DB_SCHEMA_VERSION}")
    # client.db (DATA_STORE_LAYOUT_DESIGN.md, RD27): the communication data of accounts, next to claire.db. The migration of claire.db below moves the feed tables of version 21 into it.
    from .store import client_db

    try:
        client_db.connect_client_db(client_db.client_db_path(s.db_file)).close()
    except Exception as e:  # noqa: BLE001
        print(f"migrate: client.db error: {e}", file=sys.stderr)
        return 1
    print(f"client_db schema_version={client_db.CLIENT_SCHEMA_VERSION}")

    # Service keys of the internal channels (docs/implementation/FEDERATION.md): sidecar, media daemon, bot. An existing key is not changed.
    from .api.bot_internal import bot_service_key_path
    from .api.federation_internal import ServiceKeyError, ensure_service_key, media_service_key_path, service_key_path

    try:
        ensure_service_key(service_key_path(s.data_dir))
        ensure_service_key(media_service_key_path(s.data_dir))
        ensure_service_key(bot_service_key_path(s.data_dir))
        (s.data_dir / "media_staging").mkdir(parents=True, exist_ok=True)
    except (OSError, ServiceKeyError) as e:
        print(f"migrate: internal service key error: {e}", file=sys.stderr)
        return 1

    from .store.knowledge_base import KnowledgeBaseManager

    try:
        targets = KnowledgeBaseManager(s).active_kb_settings(s)
    except Exception as exc:  # noqa: BLE001
        print(f"migrate: registry error: {exc}", file=sys.stderr)
        return 1

    grouped = _group_targets_by_db_path(targets)
    failures: list[tuple[Path, list[Any], Exception]] = []
    successes: list[tuple[Path, list[Any], int | None, int]] = []
    for _resolved, theme_settings, themes in grouped:
        conn = None
        db_file = theme_settings.db_file
        try:
            conn = dbm.connect(db_file)
            before_version = dbm.stored_schema_version(conn)
            dbm.init_db(conn)
            version = require_current_schema(conn)
            if is_new_server and Path(db_file).resolve() == Path(s.db_file).resolve():
                new_server.configure_new_server(conn)
                is_new_server = False
                print(f"migrate: new server: mode={new_server.NEW_SERVER_MODE} server_tier=none")
            successes.append((db_file, themes, before_version, version))
        except Exception as exc:  # noqa: BLE001
            failures.append((db_file, themes, exc))
        finally:
            if conn is not None:
                conn.close()

    for db_file, themes, before_version, version in successes:
        migrated_note = f" (migrated from {before_version})" if before_version is not None and before_version != version else ""
        print(f"claire_db ({db_file}): schema_version={version}{migrated_note} expected={dbm.SCHEMA_VERSION} lineage={dbm.SCHEMA_LINEAGE} kbs={len(themes)}")
    for db_file, _themes, exc in failures:
        print(f"claire_db ({db_file}): error: {exc}", file=sys.stderr)
    print(f"migrate: databases={len(grouped)} succeeded={len(successes)} failed={len(failures)} kbs={len(targets)}")
    if failures:
        return 1

    # Retire legacy Rauthy auth state idempotently and issue one-time recovery passwords when needed (BO8).
    auth_conn = None
    claire_conn = None
    try:
        auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(s.data_dir))
        claire_conn = dbm.connect_existing(s.db_file)
        retire_result = auth_db.retire_rauthy_auth_state(s.data_dir, auth_conn, claire_conn)
    except Exception as exc:  # noqa: BLE001
        print(f"migrate: rauthy retirement error: {exc}", file=sys.stderr)
        return 1
    finally:
        if claire_conn is not None:
            claire_conn.close()
        if auth_conn is not None:
            auth_conn.close()

    recovery_passwords = retire_result.get("recovery_passwords") or []
    if retire_result.get("rauthy_removed") or recovery_passwords:
        print(f"rauthy_retired: removed={bool(retire_result.get('rauthy_removed'))} recovery_passwords={len(recovery_passwords)}")
    if recovery_passwords:
        print("=== ONE-TIME RECOVERY PASSWORDS (save now; shown once) ===")
        for item in recovery_passwords:
            print(f"  account_id={item['account_id']} username={item['username']} password={item['password']}")
        print("===========================================================")

    return _migrate_plugin_store(s)


def _generate_policy_password(*, username: str | None, length: int = 24) -> str:
    """Generate a random ASCII password that satisfies auth_db password policy."""
    import secrets
    import string

    from .store import auth_db

    alphabet = string.ascii_letters + string.digits + "!@#$%^&*()-_=+"
    for _ in range(64):
        candidate = "".join(secrets.choice(alphabet) for _ in range(length))
        try:
            auth_db.check_password_policy(candidate, username=username)
            return candidate
        except auth_db.PasswordRejected:
            continue
    raise RuntimeError("failed to generate policy-compliant password")


def cmd_setup_link(args) -> int:
    """Make the one-time setup link of the first administrator (docs/implementation/ACCOUNTS.md Section 5.1)."""
    from .accounts import setup_link
    from .core import timefmt
    from .store import accounts as accounts_store
    from .store import auth_db

    s = get_settings()
    as_json = bool(getattr(args, "json", False))
    public_url = str(s.public_url or "").rstrip("/")
    if not public_url:
        print("setup-link: CLAIRE_FQDN is required", file=sys.stderr)
        return 1

    conn = dbm.connect_existing(s.db_file, readonly=True)
    try:
        status = accounts_store.AccountStore(conn).get(accounts_store.ADMIN_ACCOUNT_ID).status
    finally:
        conn.close()
    if status != "setup_required":
        # The setup page is closed. A link has no function, and a link is not made.
        if as_json:
            print(json.dumps({"ok": True, "setup_required": False}, ensure_ascii=False, indent=2))
        else:
            print("setup-link: the administrator setup is complete. A setup link is not necessary.")
        return 0

    token, expires_at = setup_link.issue(s.data_dir)
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(s.data_dir))
    try:
        auth_db.record_admin_audit(auth_conn, actor_account_id=0, action="cli.setup_link", target_account_id=accounts_store.ADMIN_ACCOUNT_ID, detail={"source": "cli", "expires_at": expires_at})
    finally:
        auth_conn.close()
    url = f"{public_url}{setup_link.SETUP_LINK_PATH}?token={token}"
    expires_text = timefmt.utc_text(expires_at)
    if as_json:
        print(json.dumps({"ok": True, "setup_required": True, "url": url, "expires_at": expires_text}, ensure_ascii=False, indent=2))
    else:
        print(f"setup_link={url}")
        print(f"expires_at={expires_text}")
        print("The link operates one time. A new link stops the link before it.")
    return 0


def cmd_reset_password(args) -> int:
    """Reset the local password for an account and revoke active sessions and OAuth tokens."""
    import getpass

    from .store import accounts as accounts_store
    from .store import auth_db

    s = get_settings()
    raw_username = str(getattr(args, "username", None) or "").strip()
    if not raw_username:
        print("reset-password: --username is required", file=sys.stderr)
        return 1

    generate = bool(getattr(args, "generate", False))
    password_stdin = bool(getattr(args, "password_stdin", False))
    keep_sessions = bool(getattr(args, "keep_sessions", False))
    as_json = bool(getattr(args, "json", False))

    if generate and password_stdin:
        print("reset-password: use either --generate or --password-stdin, not both", file=sys.stderr)
        return 1

    conn = dbm.connect_existing(s.db_file)
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(s.data_dir))
    try:
        store = accounts_store.AccountStore(conn)
        account = store.find_by_username(raw_username)
        if account is None:
            print(f"reset-password: account not found: {raw_username}", file=sys.stderr)
            return 1
        if account.status in ("deleting", "purged"):
            print(f"reset-password: account is not active/recoverable: status={account.status}", file=sys.stderr)
            return 1

        if generate:
            new_password = _generate_policy_password(username=account.username)
        elif password_stdin:
            new_password = sys.stdin.readline().rstrip("\r\n")
            if not new_password:
                print("reset-password: empty password from stdin", file=sys.stderr)
                return 1
        elif sys.stdin.isatty():
            first = getpass.getpass("New password: ")
            second = getpass.getpass("Confirm new password: ")
            if first != second:
                print("reset-password: passwords do not match", file=sys.stderr)
                return 1
            new_password = first
        else:
            print("reset-password: pass --generate or --password-stdin in non-interactive mode", file=sys.stderr)
            return 1

        try:
            auth_db.set_password(auth_conn, account.id, new_password, username=account.username)
        except auth_db.PasswordRejected as exc:
            print(f"reset-password: password rejected ({exc.reason})", file=sys.stderr)
            return 1

        revoked_sessions = 0
        revoked_oauth_tokens = 0
        if not keep_sessions:
            cur = conn.execute("DELETE FROM auth_sessions WHERE account_id=?", (account.id,))
            conn.commit()
            revoked_sessions = int(cur.rowcount)
            revoked_oauth_tokens = int(dbm.end_account_oauth_access(conn, account.id))

        auth_db.record_admin_audit(
            auth_conn,
            actor_account_id=0,
            action="cli.reset_password",
            target_account_id=account.id,
            detail={
                "source": "cli",
                "generated": generate,
                "kept_sessions": keep_sessions,
                "revoked_sessions": revoked_sessions,
                "revoked_oauth_tokens": revoked_oauth_tokens,
            },
        )
    finally:
        auth_conn.close()
        conn.close()

    if as_json:
        payload: dict[str, Any] = {
            "ok": True,
            "account_id": account.id,
            "username": account.username,
            "kept_sessions": keep_sessions,
            "revoked_sessions": revoked_sessions,
            "revoked_oauth_tokens": revoked_oauth_tokens,
        }
        if generate:
            payload["password"] = new_password
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(
            f"reset-password complete: account_id={account.id} username={account.username} "
            f"revoked_sessions={revoked_sessions} revoked_oauth_tokens={revoked_oauth_tokens}"
        )
        if generate:
            print(f"one_time_password={new_password}")
    return 0


def _idp_migrate_error(code: str, message: str, *, as_json: bool, extra: dict[str, Any] | None = None) -> int:
    if as_json:
        payload: dict[str, Any] = {"ok": False, "error": code, "message": message}
        if extra:
            payload.update(extra)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"idp-migrate-issuer: {message}", file=sys.stderr)
    return 1


def _valid_cli_issuer_arg(value: str) -> bool:
    if not value or len(value) > 512:
        return False
    return all(ord(ch) >= 0x20 and ord(ch) != 0x7F and not ch.isspace() for ch in value)


def cmd_idp_migrate_issuer(args: Any) -> int:
    """List orphaned IdP issuers or migrate linked identities to a configured OIDC entry (default: dry-run)."""
    from .store import accounts as accounts_store
    from .store import auth_db

    s = get_settings()
    as_json = bool(getattr(args, "json", False))
    list_orphans = bool(getattr(args, "list_orphans", False))
    raw_from_issuer = getattr(args, "from_issuer", None)
    raw_to_entry = getattr(args, "to_entry", None)
    apply = bool(getattr(args, "apply", False)) and not bool(getattr(args, "dry_run", False))

    entries = auth_db.load_idp_providers(s.data_dir, include_secrets=False)
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(s.data_dir))
    try:
        if list_orphans:
            if apply or raw_from_issuer is not None or raw_to_entry is not None:
                return _idp_migrate_error(
                    "invalid_request",
                    "--list-orphans cannot be combined with --from-issuer, --to-entry, or --apply",
                    as_json=as_json,
                )
            orphans = auth_db.orphaned_issuer_summaries(auth_conn, entries)
            configured = [
                {
                    "id": entry.id,
                    "display_name": entry.display_name,
                    "issuer": entry.issuer,
                    "enabled": bool(entry.enabled),
                }
                for entry in entries
                if entry.type == "oidc"
            ]
            if as_json:
                print(
                    json.dumps(
                        {
                            "ok": True,
                            "orphaned_issuers": orphans,
                            "configured_entries": configured,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            else:
                if not orphans:
                    print("Orphaned issuers: none")
                else:
                    print(f"Orphaned issuers ({len(orphans)}):")
                    for item in orphans:
                        provider_ids = ", ".join(item.get("provider_ids") or []) or "-"
                        print(
                            f"  {item['issuer']}  accounts={item['linked_accounts']}  "
                            f"identities={item['identities']}  provider_ids={provider_ids}"
                        )
                if not configured:
                    print("Configured OIDC entries: none")
                else:
                    print(f"Configured OIDC entries ({len(configured)}):")
                    for item in configured:
                        state = "enabled" if item["enabled"] else "disabled"
                        print(f"  {item['id']} ({item['display_name']}, {state})  issuer={item['issuer']}")
                if orphans and configured:
                    hint = cli_surface_command(
                        "idp-migrate-issuer",
                        "--from-issuer",
                        str(orphans[0]["issuer"]),
                        "--to-entry",
                        str(configured[0]["id"]),
                    )
                    print(f"Preview a migration with: {hint}")
            return 0

        from_issuer = str(raw_from_issuer or "").strip()
        to_entry_id = str(raw_to_entry or "").strip()
        if not from_issuer or not to_entry_id:
            return _idp_migrate_error(
                "invalid_request",
                "pass --list-orphans, or pass both --from-issuer and --to-entry",
                as_json=as_json,
            )
        if not _valid_cli_issuer_arg(from_issuer):
            return _idp_migrate_error(
                "invalid_issuer",
                "--from-issuer must be a non-empty URL of at most 512 characters with no whitespace or control characters",
                as_json=as_json,
            )

        target = next((entry for entry in entries if entry.id == to_entry_id), None)
        if target is None or target.type != "oidc" or not target.issuer:
            return _idp_migrate_error(
                "entry_not_found",
                f"configured OIDC IdP entry not found: {to_entry_id}",
                as_json=as_json,
            )

        from_key = auth_db.issuer_key(from_issuer)
        if not from_key:
            return _idp_migrate_error("invalid_issuer", "invalid --from-issuer value", as_json=as_json)
        if from_key == auth_db.served_issuer(target):
            return _idp_migrate_error(
                "same_issuer",
                f"--from-issuer already matches target entry '{target.id}' ({target.issuer})",
                as_json=as_json,
            )
        if any(auth_db.served_issuer(entry) == from_key for entry in entries):
            return _idp_migrate_error(
                "issuer_still_configured",
                f"issuer is still served by a configured IdP entry: {from_issuer}",
                as_json=as_json,
            )

        def _delete_sessions(nonces: list[str]) -> None:
            conn = dbm.connect_existing(s.db_file)
            try:
                accounts_store.delete_sessions_by_nonce(conn, nonces)
                conn.commit()
            finally:
                conn.close()

        try:
            result = auth_db.migrate_idp_issuer(
                auth_conn,
                from_issuer=from_issuer,
                to_issuer=target.issuer,
                target_provider_id=target.id,
                delete_sessions=_delete_sessions if apply else None,
                dry_run=not apply,
            )
        except auth_db.IdpIssuerMigrationConflictError as exc:
            return _idp_migrate_error(
                "issuer_migration_conflict",
                f"migration aborted: {exc.conflict_count} conflicting subject(s) already linked under target issuer",
                as_json=as_json,
                extra={"conflict_count": exc.conflict_count},
            )
        except ValueError as exc:
            return _idp_migrate_error(str(exc) or "invalid_request", f"migration rejected: {exc}", as_json=as_json)

        if apply and result.migrated_identities > 0:
            auth_db.record_admin_audit(
                auth_conn,
                actor_account_id=accounts_store.ADMIN_ACCOUNT_ID,
                action="idp.issuer_migrate",
                detail={
                    "provider": target.id,
                    "from_issuer": result.from_issuer,
                    "to_issuer": result.to_issuer,
                    "migrated_identities": result.migrated_identities,
                    "affected_accounts": result.affected_accounts,
                    "cleared_grants": result.cleared_grants,
                    "updated_suspended_grants": result.updated_suspended_grants,
                    "ended_sessions": result.ended_sessions,
                    "via": "cli",
                },
            )
    finally:
        auth_conn.close()

    if as_json:
        print(
            json.dumps(
                {
                    "ok": True,
                    "dry_run": result.dry_run,
                    "provider_id": result.provider_id,
                    "from_issuer": result.from_issuer,
                    "to_issuer": result.to_issuer,
                    "migrated_identities": result.migrated_identities,
                    "affected_accounts": result.affected_accounts,
                    "cleared_grants": result.cleared_grants,
                    "updated_suspended_grants": result.updated_suspended_grants,
                    "ended_sessions": result.ended_sessions,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    elif result.migrated_identities == 0:
        print(f"idp-migrate-issuer: no linked identities found for issuer: {from_issuer}")
    else:
        apply_hint = cli_surface_command(
            "idp-migrate-issuer",
            "--from-issuer",
            from_issuer,
            "--to-entry",
            target.id,
            "--apply",
            apply=True,
        )
        mode = "[applied]" if apply else f"[dry-run; use `{apply_hint}` to apply]"
        print(
            f"{mode} IdP issuer migration: provider={result.provider_id} "
            f"from={result.from_issuer} to={result.to_issuer} "
            f"migrated_identities={result.migrated_identities} "
            f"affected_accounts={result.affected_accounts} "
            f"cleared_grants={result.cleared_grants} "
            f"updated_suspended_grants={result.updated_suspended_grants} "
            f"ended_sessions={result.ended_sessions}"
        )
    return 0


def _parse_reembed_target_space(raw_target: str, default_provider: str) -> tuple[str, str, int, str]:
    """Parse --target-space value (canonical space_id or model shorthand) into (provider, model, dim, space_id)."""
    from .extract.gemini_provider import classify_gemini_embed_model
    from .store.vectors import DEFAULT_EMBED_DIM, MOCK_EMBED_MODEL, canonical_space_id, parse_space_id

    clean = str(raw_target or "").strip()
    if ":" in clean:
        prov_slug, model_name, dim, _pfv = parse_space_id(clean)
        eff_prov = "gemini" if prov_slug == "google" else prov_slug
        if model_name.startswith("gemini-embedding") or eff_prov == "gemini":
            classify_gemini_embed_model(model_name)
        return eff_prov, model_name, dim, clean
    model_name = clean
    eff_prov = str(default_provider or "gemini").strip() or "gemini"
    if model_name == MOCK_EMBED_MODEL:
        eff_prov = "mock"
        dim = 64
    else:
        classify_gemini_embed_model(model_name)
        eff_prov = "gemini"
        dim = DEFAULT_EMBED_DIM
    return eff_prov, model_name, dim, canonical_space_id(eff_prov, model_name, dim=dim)


def cmd_reembed(args) -> int:
    """테마의 모든 엔티티를 온톨로지 프레임 및 임베딩 모델로 재임베딩·그림자 백필·임계값 검증·무중단 컷오버."""
    from .extract.frame import format_entity_frame
    from .extract.resolver import _call_provider_embed
    from .ingest.service import IngestService
    from .store.vectors import canonical_space_id, make_vector_store, read_embed_pin, read_kb_embedding_spaces, resolve_embed_identity

    s, theme = get_effective_settings(args)
    tid = theme.id if theme is not None else int(getattr(s, "kb_id", 0) or 0)
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    vstore = make_vector_store(conn, "brute", kb_id=tid)
    raw_target = str(getattr(args, "target_space", None) or "").strip()
    mode = str(getattr(args, "mode", None) or "sync").strip().lower()
    do_calibrate = bool(getattr(args, "calibrate", False))
    do_cutover = bool(getattr(args, "cutover", False))
    no_cutover = bool(getattr(args, "no_cutover", False))
    dry_run = bool(getattr(args, "dry_run", False))
    limit = getattr(args, "limit", 0) or 0

    if not raw_target and do_calibrate and not do_cutover:
        cal = vstore.calibrate_theme_embeddings(tid)
        print(f"Theme {tid} embedding calibration (thresholds={cal['thresholds']}):")
        print(f"  active: {cal['active']}")
        if cal["target"] is not None:
            print(f"  target: {cal['target']}")
        conn.close()
        return 0

    if not raw_target and do_cutover:
        promoted = vstore.cutover_target_space(tid)
        print(f"Theme {tid} cutover complete: active_space_id={promoted}")
        if do_calibrate:
            cal = vstore.calibrate_theme_embeddings(tid)
            print(f"Theme {tid} post-cutover calibration: {cal['active']}")
        conn.close()
        return 0

    svc = IngestService(s)
    provider = svc.provider

    ents = dbm.all_entities(conn, kb_id=tid)
    if not ents:
        print("No entity to embed again.")
        conn.close()
        return 0

    if limit > 0:
        ents = ents[:limit]

    provider_name = getattr(provider, "name", "?")
    ident = resolve_embed_identity(provider, s)

    if raw_target:
        target_prov, target_model, target_dim, target_sid = _parse_reembed_target_space(raw_target, ident.provider or provider_name)
        active_sid, _ = read_kb_embedding_spaces(conn, tid)
        print(f"Theme {tid}: shadow backfill into {target_sid} (mode={mode}, entities={len(ents)}, active={active_sid or 'none'}, dry_run={dry_run})")
        if dry_run:
            conn.close()
            return 0
        vstore.start_shadow_backfill(tid, target_model=target_model, embed_provider=target_prov, dim=target_dim, target_space_id=target_sid)
        success = 0
        failed = 0
        if mode == "batch" and hasattr(provider, "embed_batch_job"):
            frames = [format_entity_frame(ent) for ent in ents]
            titles = [ent.name for ent in ents]
            vectors = provider.embed_batch_job(frames, task_type="RETRIEVAL_DOCUMENT", titles=titles, model=target_model, output_dimensionality=target_dim)
            for ent, vec in zip(ents, vectors):
                vstore.put(ent.id, vec, target_model, tid, embed_provider=target_prov, space_id=target_sid)
                success += 1
        elif mode == "batch" and hasattr(provider, "embed_many"):
            frames = [format_entity_frame(ent) for ent in ents]
            titles = [ent.name for ent in ents]
            vectors = provider.embed_many(frames, task_type="RETRIEVAL_DOCUMENT", titles=titles, model=target_model, output_dimensionality=target_dim)
            for ent, vec in zip(ents, vectors):
                vstore.put(ent.id, vec, target_model, tid, embed_provider=target_prov, space_id=target_sid)
                success += 1
        else:
            for i, ent in enumerate(ents, 1):
                frame_text = format_entity_frame(ent)
                try:
                    vec = _call_provider_embed(provider, frame_text, title=ent.name, model=target_model, dim=target_dim)
                    if not vec:
                        raise RuntimeError("empty embedding vector returned")
                    vstore.put(ent.id, vec, target_model, tid, embed_provider=target_prov, space_id=target_sid)
                    success += 1
                    if i % 10 == 0 or i == len(ents):
                        print(f"  [{i}/{len(ents)}] {ent.name} ({ent.type}) shadow-embedded")
                except Exception as e:
                    failed += 1
                    print(f"  [{i}/{len(ents)}] {ent.name} failed: {e}")
        if do_calibrate:
            cal = vstore.calibrate_theme_embeddings(tid, target_space_id=target_sid)
            print(f"Theme {tid} shadow calibration (thresholds={cal['thresholds']}):")
            print(f"  active: {cal['active']}")
            print(f"  target: {cal['target']}")
        if do_cutover and not no_cutover and failed == 0 and success > 0:
            promoted = vstore.cutover_target_space(tid)
            print(f"Theme {tid} cutover complete: active_space_id={promoted}")
        conn.close()
        print(f"\nShadow backfill done: {success} of {len(ents)} succeeded, {failed} failed (space={target_sid})")
        return 0 if failed == 0 else 1

    model_name = ident.model
    if not model_name:
        print("The embedding model is not known. Claire does not embed again.")
        conn.close()
        return 1
    old_pin = read_embed_pin(conn, tid)

    print(
        f"Theme {tid}: embedding of {len(ents)} entities starts (provider={provider_name}, model={model_name}, "
        f"pinned={old_pin.model if old_pin else 'none'}, dry_run={dry_run})"
    )

    success = 0
    failed = 0
    items: list[tuple[str, list[float]]] = []

    for i, ent in enumerate(ents, 1):
        frame_text = format_entity_frame(ent)
        try:
            if not dry_run:
                vec = provider.embed(
                    frame_text, task_type="RETRIEVAL_DOCUMENT", title=ent.name
                )
                items.append((ent.id, vec))
            success += 1
            if i % 10 == 0 or i == len(ents):
                print(f"  [{i}/{len(ents)}] {ent.name} ({ent.type}) done")
        except Exception as e:
            failed += 1
            print(f"  [{i}/{len(ents)}] {ent.name} failed: {e}")

    if not dry_run:
        if items:
            vstore.replace_theme_embeddings(
                tid, embed_provider=ident.provider or None, model=model_name, items=items
            )
            print(f"Theme {tid} embedding pinned: {model_name} (vectors of other models deleted)")
        else:
            print("No new vector. The pin and the old vectors stay.")

    if do_calibrate:
        cal = vstore.calibrate_theme_embeddings(tid, target_space_id=canonical_space_id(ident.provider, model_name))
        print(f"Theme {tid} calibration: {cal['active']}")

    conn.close()
    print(f"\nEmbedding done: {success} of {len(ents)} succeeded, {failed} failed")
    return 0 if failed == 0 else 1


def cmd_link_relations(args) -> int:
    """기존 지식 그래프 내의 엔티티 간 벡터 유사도 기반 관계(Edge) 자동 발굴 및 수립 (Phase 2)."""
    from .extract.provider import RelationCandidate
    from .ingest.service import IngestService
    from .ontology.registry import classify_relation_type
    from .store.graph import GraphStore
    from .store.vectors import make_vector_store

    s, theme = get_effective_settings(args)
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    vstore = make_vector_store(conn, "brute")
    gstore = GraphStore(conn)
    svc = IngestService(s)
    provider = svc.provider

    ents = dbm.all_entities(conn, kb_id=dbm.ANY_KB)
    if not ents:
        print("No entity to analyze.")
        conn.close()
        return 0

    limit = getattr(args, "limit", 50) or 50
    min_score = getattr(args, "min_score", None)
    if min_score is None:
        min_score = getattr(s, "sim_tier_relational", 0.70)
    max_score = getattr(s, "sim_tier_auto_merge", 0.93)
    dry_run = getattr(args, "dry_run", False)
    provider_name = getattr(provider, "name", "?")

    print(
        f"Analysis of automatic relations in the knowledge graph starts ({len(ents)} nodes, provider={provider_name}, "
        f"score=[{min_score:.2f}, {max_score:.2f}), limit={limit}, dry_run={dry_run})"
    )

    candidates: list[tuple[Entity, Entity, float]] = []
    seen_pairs = set()

    for ent in ents:
        vec = vstore.get(ent.id)
        if not vec:
            continue
        hits = vstore.search(
            vec, limit=16, adaptive_center=s.vector_adaptive_centering
        )
        for cand_id, score in hits:
            if cand_id == ent.id or score < min_score or score >= max_score:
                continue
            pair_key = (min(ent.id, cand_id), max(ent.id, cand_id))
            if pair_key in seen_pairs:
                continue
            seen_pairs.add(pair_key)
            if gstore.has_edge(ent.id, cand_id, bidirectional=True):
                continue
            cand_ent = dbm.get_entity(conn, cand_id, kb_id=dbm.ANY_KB)
            if cand_ent:
                candidates.append((ent, cand_ent, score))

    if not candidates:
        print("Claire found no pair of unlinked entities to link.")
        conn.close()
        return 0

    candidates.sort(key=lambda x: x[2], reverse=True)
    if limit > 0:
        candidates = candidates[:limit]

    print(f"\nThe relation judge examines {len(candidates)} candidate pairs...")

    created_count = 0
    rejected_count = 0
    from .collaboration import worldview as worldview_mod
    from .extract.provider import _accepts_kwarg
    from .ingest.extraction_store import judge_pair_worldview

    # The knowledge type of the knowledge base gives the effective worldview of a not-judged entity (rule U9); None for a personal knowledge base.
    kb_type = worldview_mod.kb_knowledge_type(conn, int(svc.kb_id))

    for i, (ent_a, ent_b, score) in enumerate(candidates, 1):
        rc = RelationCandidate(
            entity_a_name=ent_a.name,
            entity_a_type=ent_a.type,
            entity_a_observations=ent_a.observations[:5],
            entity_a_aliases=ent_a.aliases[:5],
            entity_b_name=ent_b.name,
            entity_b_type=ent_b.type,
            entity_b_observations=ent_b.observations[:5],
            entity_b_aliases=ent_b.aliases[:5],
            similarity_score=score,
            context="Batch Knowledge Graph Linking (Phase 2)",
        )

        try:
            if _accepts_kwarg(provider.judge_relationship, "worldview"):
                # The worldview of the prompt is the worldview of the pair, the rule of the ingestion (``judge_pair_worldview``, KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 5), from the effective worldview of each entity (rule U9).
                pair_wv = judge_pair_worldview(worldview_mod.effective_unit_worldview(kb_type, ent_a.worldview), worldview_mod.effective_unit_worldview(kb_type, ent_b.worldview))
                judge_fn: Any = provider.judge_relationship
                judgement = judge_fn(rc, worldview=pair_wv)
            else:
                judgement = provider.judge_relationship(rc)
        except Exception as e:
            print(f"  [{i}/{len(candidates)}] {ent_a.name} ↔ {ent_b.name} judge error: {e}")
            continue

        if judgement and judgement.has_relation and judgement.relation_type:
            rtype, _ = classify_relation_type(judgement.relation_type)
            if judgement.direction == "backward":
                s_id, t_id = ent_b.id, ent_a.id
                s_name, t_name = ent_b.name, ent_a.name
            else:
                s_id, t_id = ent_a.id, ent_b.id
                s_name, t_name = ent_a.name, ent_b.name

            if not dry_run:
                gstore.add_edge(
                    s_id,
                    t_id,
                    rtype,
                    confidence=judgement.confidence,
                    sources=["cli:link-relations"],
                )
                if judgement.direction == "bidirectional":
                    gstore.add_edge(
                        t_id,
                        s_id,
                        rtype,
                        confidence=judgement.confidence,
                        sources=["cli:link-relations"],
                    )
            created_count += 1
            action_badge = "[DRY-RUN] " if dry_run else ""
            print(
                f"  [{i}/{len(candidates)}] {action_badge}✅ Relation made: {s_name} -> {t_name} "
                f"({rtype}, conf={judgement.confidence:.2f}) — reason: {judgement.reason}"
            )
        else:
            rejected_count += 1
            reason_text = judgement.reason if judgement else "no relation"
            print(f"  [{i}/{len(candidates)}] ❌ Relation refused: {ent_a.name} ↔ {ent_b.name} — reason: {reason_text}")

    conn.close()
    dry_prefix = "(dry run) " if dry_run else ""
    print(f"\n{dry_prefix}Relations done: {created_count} made, {rejected_count} refused, of {len(candidates)} pairs")
    return 0


def cmd_entity_select_label(args) -> int:
    """엔티티의 기존 별칭 중 하나를 선택하여 대표 레이블로 전환."""
    s, theme = get_effective_settings(args)
    if theme:
        print(f"[Theme: #{theme.id} - {theme.label}]")
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)

    target = getattr(args, "target", "") or ""
    to_alias = getattr(args, "to", "") or getattr(args, "label", "") or ""
    apply = getattr(args, "apply", False)
    as_json = getattr(args, "json", False)

    if not target or not to_alias:
        print("Give the entity and the alias to select (--to).", file=sys.stderr)
        conn.close()
        return 2

    try:
        ent = dbm.get_entity(conn, target, kb_id=dbm.ANY_KB)
        if ent is None:
            cands = dbm.find_entities_by_name_or_alias(conn, target, kb_id=dbm.ANY_KB)
            if len(cands) == 1:
                ent = cands[0]
            elif len(cands) > 1:
                print(f"Error: The identifier '{target}' agrees with more than one entity ({len(cands)}).", file=sys.stderr)
                conn.close()
                return 1
            else:
                print(f"Error: The entity is not found: '{target}'", file=sys.stderr)
                conn.close()
                return 1

        from .ontology.base import normalize_name

        norm_to = normalize_name(to_alias)
        matched_alias = next((a for a in ent.aliases if normalize_name(a) == norm_to), None)
        if matched_alias is None:
            print(f"Error: '{to_alias}' is not an alias of the entity '{ent.name}'.", file=sys.stderr)
            print(f"  Aliases now: {ent.aliases}", file=sys.stderr)
            conn.close()
            return 1

        old_name = ent.name
        new_aliases = [
            a for a in ent.aliases
            if normalize_name(a) != norm_to and normalize_name(a) != normalize_name(old_name)
        ]
        new_aliases.append(old_name)
        new_aliases = sorted(set(new_aliases))

        result_info = {
            "id": ent.id,
            "old_name": old_name,
            "new_name": matched_alias,
            "aliases_before": ent.aliases,
            "aliases_after": new_aliases,
            "applied": apply,
        }

        if apply:
            updated = dbm.select_entity_primary_label(conn, ent.id, matched_alias, kb_id=dbm.ANY_KB)
            result_info["applied"] = True
            result_info["aliases_after"] = updated.aliases

        if as_json:
            print(json.dumps(result_info, ensure_ascii=False, indent=2))
        else:
            mode = "[applied]" if apply else "[preview (dry-run; use --apply to apply)]"
            print(f"{mode} Change of the main label of the entity:")
            print(f"  ID: {ent.id}")
            print(f"  Main label: '{old_name}' -> '{matched_alias}'")
            print(f"  Aliases: {ent.aliases} -> {result_info['aliases_after']}")
        return 0
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()


def cmd_entity_batch_labels(args) -> int:
    """대량 매핑 규칙 파일(JSON/YAML)을 기반으로 대표 레이블 일괄 전환."""
    rules_file = Path(getattr(args, "rules", "") or "")
    if not rules_file.exists() or not rules_file.is_file():
        print(f"Error: The mapping rule file is not found: {rules_file}", file=sys.stderr)
        return 2

    content = rules_file.read_text(encoding="utf-8").strip()
    mappings: dict[str, str] = {}
    try:
        data = json.loads(content)
        if isinstance(data, dict):
            raw = data.get("mappings") or data.get("labels") or data.get("renames") or data
            if not isinstance(raw, dict):
                raise ValueError("mappings must be a dictionary of target -> new_primary_alias")
            mappings = {str(k): str(v) for k, v in raw.items()}
        elif isinstance(data, list):
            for item in data:
                t = item.get("target") or item.get("id") or item.get("name")
                a = item.get("alias") or item.get("label") or item.get("to")
                if t and a:
                    mappings[str(t)] = str(a)
    except Exception as exc:
        print(f"Error: Claire cannot parse the rule file: {exc}", file=sys.stderr)
        return 2

    s, theme = get_effective_settings(args)
    if theme:
        print(f"[Theme: #{theme.id} - {theme.label}]")
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)

    apply = getattr(args, "apply", False)
    as_json = getattr(args, "json", False)

    try:
        res = dbm.batch_select_primary_labels(conn, mappings, dry_run=not apply)
        if as_json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            mode = "[applied]" if apply else "[preview (dry-run; use --apply to apply)]"
            print(f"{mode} Bulk change of main labels: {res['planned']} planned or applied, {res['failed']} failed, of {res['total']}")
            for item in res["results"]:
                print(f"  ✓ [{item['id']}] '{item['old_name']}' -> '{item['new_name']}'")
            for err in res["errors"]:
                print(f"  ✗ [{err['target']}] -> '{err['chosen']}': {err['error']}", file=sys.stderr)
        return 0 if res["failed"] == 0 else 1
    finally:
        conn.close()


def cmd_providers(args) -> int:
    from .core.provider_manager import get_provider_manager

    s = get_settings()
    pm = get_provider_manager(s.data_dir)
    action = getattr(args, "provider_action", "list") or "list"

    if action == "migrate":
        migrated = pm.migrate_from_env_if_needed(force=True)
        if migrated:
            print(f"✅ The provider settings moved to {pm.registry_path}. The variables in the env file are now comments.")
        else:
            print(f"ℹ️ The migration is already complete ({pm.registry_path}).")
        return 0

    # list
    cfg = pm.get_sanitized_config()
    print("⚡ Claire Bible Providers (WebUI-managed)")
    print(f"  config file     : {pm.registry_path}")
    print(f"  active provider : {cfg.get('active_provider')}")
    print(f"  effective prov  : {s.effective_provider}")
    print(f"  effective stt   : {s.effective_stt_provider}")
    print("\n[Registered provider settings]")
    for name, p_data in cfg.get("providers", {}).items():
        print(f"  • {name}:")
        for k, v in p_data.items():
            print(f"      {k}: {v}")
    return 0


def _resolve_graph_bundle_kb(tm: Any, theme_ref: Any) -> Any:
    """Resolve a KB by public number (``>= 2^56``), internal ID, or label for bundle CLI commands."""
    from .store.knowledge_base import KnowledgeBaseNotFound

    if theme_ref is not None and str(theme_ref).strip() != "":
        try:
            return tm.get_kb_by_reference(theme_ref)
        except KnowledgeBaseNotFound:
            pass
    return tm.get_kb(theme_ref, label_match="partial")


def cmd_export_graph(args: Any) -> int:
    """Export knowledge graph topology to a compressed bundle."""
    from .ops.graph_bundle import create_graph_bundle

    s = get_settings()
    theme_ref = getattr(args, "theme", 0)
    output_path = getattr(args, "output", None)
    kb_id: int | str = theme_ref

    try:
        from .store.knowledge_base import get_kb_manager

        tm = get_kb_manager(s)
        kb_id = _resolve_graph_bundle_kb(tm, theme_ref).id
    except Exception as exc:
        print(f"Error: failed to export graph bundle: {exc}", file=sys.stderr)
        return 1

    try:
        info = create_graph_bundle(
            settings=s,
            kb_id=kb_id,
            request_context={"channel": "cli"},
            output_path=output_path,
        )
    except Exception as exc:
        print(f"Error: failed to export graph bundle: {exc}", file=sys.stderr)
        return 1

    if getattr(args, "json", False):
        print(json.dumps(info.to_dict(), ensure_ascii=False, indent=2))
        return 0

    print("=" * 60)
    print("Graph Data Bundle Export Completed")
    print(f"• Bundle ID       : {info.bundle_id}")
    print(f"• Theme ID        : {info.kb_id}")
    print(f"• Entities        : {info.entities_count}")
    print(f"• Relations       : {info.relations_count}")
    print(f"• Documents       : {info.documents_count}")
    if info.shared:
        print(f"• Contributions   : {info.contributions_count} (shared knowledge base: visible content only)")
    if info.review:
        print(
            f"• Review Evidence : decisions={info.review.get('decisions', 0)} "
            f"(traced {info.review.get('decisions_with_candidates', 0)}), "
            f"candidate_pairs={info.review.get('candidate_pairs', 0)} ({info.review.get('candidate_pairs_status')}), "
            f"judge_calls={info.review.get('judge_calls', 0)} ({info.review.get('judge_calls_status')}), "
            f"jev_shadow={info.review.get('shadow_decisions', 0)} decisions/"
            f"{info.review.get('shadow_pairs_scored', 0)} pairs"
        )
    print(f"• Archive Path    : {info.filepath}")
    print(f"• Size            : {info.size_bytes} bytes ({info.size_bytes / 1024:.1f} KB)")
    print(f"• Download Token  : {info.token}")
    print("=" * 60)
    return 0


def cmd_import_graph(args: Any) -> int:
    """Import knowledge graph topology from a bundle archive."""
    from .ops.graph_bundle import import_graph_bundle

    s = get_settings()
    bundle_path = getattr(args, "bundle_path", "")
    theme_ref = getattr(args, "theme", None)
    target_db = getattr(args, "target_db", None)
    target_kb_id: int | None = None
    has_theme_ref = theme_ref is not None and str(theme_ref).strip() != ""

    if not target_db:
        target_db = s.db_file
        if has_theme_ref:
            try:
                from .store.knowledge_base import get_kb_manager

                tm = get_kb_manager(s)
                target_kb_id = _resolve_graph_bundle_kb(tm, theme_ref).id
            except Exception as exc:
                print(f"Error: failed to import graph bundle: {exc}", file=sys.stderr)
                return 1
    elif has_theme_ref:
        ref_str = str(theme_ref).strip()
        if ref_str.isdigit() and int(ref_str) < (1 << 56):
            target_kb_id = int(ref_str)
        elif Path(target_db).exists():
            try:
                from .store.knowledge_base import get_kb_manager

                s_target = s.model_copy(update={"db_path": str(target_db)}) if hasattr(s, "model_copy") else s
                target_kb_id = _resolve_graph_bundle_kb(get_kb_manager(s_target), theme_ref).id
            except Exception as exc:
                print(f"Error: failed to import graph bundle: {exc}", file=sys.stderr)
                return 1
        else:
            print(f"Error: failed to import graph bundle: unknown theme reference {theme_ref!r}", file=sys.stderr)
            return 1

    try:
        result = import_graph_bundle(target_db_path=target_db, bundle_path=bundle_path, target_kb_id=target_kb_id)
    except Exception as exc:
        print(f"Error: failed to import graph bundle: {exc}", file=sys.stderr)
        return 1

    if getattr(args, "json", False):
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    print("=" * 60)
    print("Graph Data Bundle Import Completed")
    print(f"• Bundle ID       : {result.get('bundle_id')}")
    print(f"• Target DB       : {result.get('target_db_path')}")
    print(f"• Entities        : {result.get('entities_count')}")
    print(f"• Relations       : {result.get('relations_count')}")
    print(f"• Documents       : {result.get('documents_count')}")
    if result.get("review_tables"):
        print(f"• Review Evidence : bundle-only, not imported ({sum(result['review_tables'].values())} rows)")
    print("=" * 60)
    return 0



def cmd_tbox_reconcile(args: Any) -> int:
    """Run deterministic TBox symmetry, bounded transitivity, and contradiction reconciliation (default: dry-run)."""
    from .store.inference import ReconcileSummary, reconcile_all_kbs, reconcile_kb
    from .store.knowledge_base import KnowledgeBaseManager, KnowledgeBaseNotFound

    apply = bool(getattr(args, "apply", False)) and not bool(getattr(args, "dry_run", False))
    migrate_legacy = bool(getattr(args, "migrate_legacy", False))
    max_hops = int(getattr(args, "max_hops", 2))
    if not (2 <= max_hops <= 3):
        raise ValueError(f"--max-hops must be 2 or 3, got {max_hops}")

    s = get_settings()
    db_existed = s.db_file.is_file()
    if not apply:
        if not db_existed:
            raise RuntimeError(f"Database not found: {s.db_file} (run '{cli_migrate_remedy()}' or pass --apply first)")
        conn = dbm.connect_existing(s.db_file, readonly=True)
    else:
        conn = dbm.connect(s.db_file)
    try:
        needs_init = apply and not (db_existed and dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION and dbm.stored_schema_lineage(conn) == dbm.SCHEMA_LINEAGE)
        if apply:
            if needs_init:
                dbm.init_db(conn)
        else:
            dbm.require_current_schema(conn)
        kb_ref = getattr(args, "kb", None)
        if kb_ref is not None and str(kb_ref).strip() != "":
            ref_str = str(kb_ref).strip()
            tm = KnowledgeBaseManager(s, writable=needs_init)
            try:
                if ref_str.casefold() == "personal":
                    target_kb = tm.personal_kb_for(dbm.ADMIN_ACCOUNT_ID)
                else:
                    try:
                        target_kb = tm.get_kb_by_reference(ref_str)
                    except KnowledgeBaseNotFound:
                        target_kb = tm.get_kb(ref_str, label_match="exact")
            except (KnowledgeBaseNotFound, KeyError) as exc:
                raise ValueError(f"Knowledge base not found: {ref_str}") from exc
            rep = reconcile_kb(conn, kb_id=target_kb.id, dry_run=not apply, max_hops=max_hops, migrate_legacy=migrate_legacy)
            summary = ReconcileSummary(
                dry_run=not apply,
                applied=apply,
                max_hops=max_hops,
                kbs_scanned=1,
                backfilled_propositions=rep.backfilled_propositions,
                legacy_migrated=rep.legacy_migrated,
                entities_merged=rep.entities_merged,
                symmetry_added=rep.symmetry_added,
                transitive_added=rep.transitive_added,
                contradictions_found=rep.contradictions_found,
                propositions_tagged=rep.propositions_tagged,
                conflicts_cleared=rep.conflicts_cleared,
                per_kb=[rep.to_dict()],
            )
        else:
            summary = reconcile_all_kbs(conn, dry_run=not apply, max_hops=max_hops, migrate_legacy=migrate_legacy)
    finally:
        conn.close()

    if getattr(args, "json", False):
        print(json.dumps(summary.to_dict(), ensure_ascii=False))
    else:
        reconcile_flags: list[str] = []
        if kb_ref is not None and str(kb_ref).strip() != "":
            reconcile_flags.extend(["--kb", str(kb_ref).strip()])
        if max_hops != 2:
            reconcile_flags.extend(["--max-hops", str(max_hops)])
        if migrate_legacy:
            reconcile_flags.append("--migrate-legacy")
        apply_hint = cli_surface_command("tbox-reconcile", *reconcile_flags, "--apply", apply=True)
        mode = "[applied]" if apply else f"[dry-run; use `{apply_hint}` to materialize]"
        print(f"{mode} TBox reconcile: kbs={summary.kbs_scanned} · backfilled={summary.backfilled_propositions} · migrated={summary.legacy_migrated} · entities_merged={summary.entities_merged} · symmetry={summary.symmetry_added} · transitive={summary.transitive_added} · contradictions={summary.contradictions_found} · tagged={summary.propositions_tagged} · cleared={summary.conflicts_cleared}")
    return 0


def _presentation_kb_query(s: Any) -> str:
    """``/p/presentation`` has no namespace: the parameter ``kb`` (number) selects the knowledge base (design Section 5.2 rule 2)."""
    try:
        conn = dbm.connect_existing(s.db_file, readonly=True)
        try:
            row = conn.execute("SELECT number FROM knowledge_bases WHERE id=?", (int(getattr(s, "kb_id", 0) or 0),)).fetchone()
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        return ""
    if row is None or row[0] is None:
        return ""
    return "&kb=" + ids.format_public_id(int(row[0]))

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="claire",
        description="Claire Bible — Autonomous Knowledge Graph and Synthesis Engine",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Quick Reference:\n"
            "  claire ingest <url|text|file>      # Ingest document and extract knowledge graph\n"
            "  claire search <query>              # Hybrid search (BM25 + vectors + LLM summary)\n"
            "  claire doctor --heal               # Diagnose the graph and clean up broken references\n"
            "  claire health                      # Check system health status (JSON)\n"
            "  claire reprocess <target> --apply  # Reprocess summary, detail, graph, and format\n"
            "  claire queue status                # Inspect asynchronous processing queues\n"
            "  claire kb list                     # Manage the knowledge bases\n"
            "  claire presentation generate <doc> # Generate Asciidoctor reveal.js presentation\n"
            "\n"
            "Execution Surfaces (docs/PRINCIPLES.md C5):\n"
            "  Deployed host lifecycle: ./cb-manuscript <command> (update, preflight, health, status, logs, backup, restore)\n"
            "  Deployed host app CLI:   ./cb-manuscript app <command> (use ./cb-manuscript app --advanced <command> --apply for guarded maintenance such as tbox-reconcile --apply and recanonicalize --apply)\n"
            "  Local checkout dev:      uv run claire <command>\n"
            "\n"
            "Detailed Documentation: docs/implementation/COMMANDS.md"
        ),
    )
    p.add_argument("--json", action="store_true", help="output result in JSON format")
    sub = p.add_subparsers(dest="cmd", required=True)

    from .plugin_host.cli import add_parser as _add_plugin_parser

    _add_plugin_parser(sub)

    sub.add_parser(
        "preflight",
        help="check environment, python, provider, and settings",
        description="Check Python environment, AI providers, SQLite vectors, database connections, and settings.",
    ).set_defaults(func=cmd_preflight)

    doc_p = sub.add_parser(
        "doctor",
        help="diagnose knowledge graph and database integrity, and clean up broken references",
        description="Diagnose knowledge graph and DB integrity issues. The option --heal does the broken reference cleanup.",
    )
    doc_p.add_argument(
        "--heal",
        "--apply",
        action="store_true",
        dest="heal",
        help="clean up the broken references that the diagnosis found (dangling relations, orphan entities, FTS sync)",
    )
    doc_p.add_argument(
        "--yes",
        "-y",
        action="store_true",
        help="confirm without interactive prompt",
    )
    doc_p.add_argument(
        "--json",
        action="store_true",
        help="output diagnosis report in JSON format",
    )
    doc_p.add_argument("-t", "--theme", default=None, help="target theme ID, sequence number, or label")
    doc_p.set_defaults(func=cmd_doctor)

    ptel = sub.add_parser(
        "telemetry",
        help="inspect LLM/CLI provider execution telemetry and Google block diagnostics",
        description="Inspect LLM/CLI provider execution telemetry, latency, errors, and Google policy block diagnostics.",
    )
    ptel.add_argument("--limit", type=int, default=30, help="maximum number of telemetry records to show (default: 30)")
    ptel.add_argument("--failed", action="store_true", help="show only failed or degraded invocations")
    ptel.add_argument("--doc", type=str, default=None, help="filter records by document ID")
    ptel.add_argument("--provider", type=str, default=None, help="filter records by provider name (e.g. gemini, mock)")
    ptel.add_argument("--stats", action="store_true", help="show aggregate telemetry statistics (success rate, latency percentiles, error causes)")
    ptel.add_argument("--json", action="store_true", help="output records in JSON format")
    ptel.add_argument("--prune", type=int, default=None, metavar="DAYS", help="prune records older than specified number of days (e.g. 14)")
    ptel.set_defaults(func=cmd_telemetry)

    psb = sub.add_parser(
        "support-bundle",
        help="generate zstd-compressed Support Bundle for RCA and troubleshooting (auto-purged after 6h)",
        description="Generate a zstd-compressed archive containing telemetry, diagnostics, and configurations for root cause analysis (auto-purged after 6 hours).",
    )
    psb.add_argument("--days", type=int, default=1, help="days of data to include (default: 1, cannot exceed telemetry retention limit)")
    psb.add_argument("--target", type=str, default=None, help="track specific document by permalink (e.g. /silvercord/xxx), token, or doc ID")
    psb.add_argument("--list", action="store_true", help="list active unexpired support bundles")
    psb.add_argument("--purge", action="store_true", help="purge all expired support bundles immediately")
    psb.add_argument("--json", action="store_true", help="output bundle metadata in JSON format")
    psb.set_defaults(func=cmd_support_bundle)

    prl_times = sub.add_parser(
        "request-latency",
        help="summarize HTTP response times and browser interaction times from the API access log",
        description="Summarize the HTTP response times and the browser interaction times from the API log files of the log directory (CLAIRE_LOG_DIR): totals, routes over the budget, routes repeated in one burst of requests, and controls over the budget.",
    )
    prl_times.add_argument("--days", type=int, default=1, help="days of log lines to read (default: 1, minimum: 1)")
    prl_times.add_argument("--budget-ms", type=float, default=250.0, help="the budget in milliseconds: a time above it is over budget (default: 250)")
    prl_times.add_argument("--json", action="store_true", help="output the full summary in JSON format")
    prl_times.set_defaults(func=cmd_request_latency)

    psa = sub.add_parser(
        "security-audit",
        help="run read-only security posture checks and access-log anomaly detection",
        description="Inspect runtime security settings, auth key file permissions, OAuth/auth transient backlogs, and dated API access logs for automated probing bursts.",
    )
    psa.add_argument("--hours", type=int, default=24, help="hours of API access logs to scan (default: 24, minimum: 1)")
    psa.add_argument("--fail-on-alert", action="store_true", help="exit with status 1 when status is alert")
    psa.add_argument("--notify", action="store_true", help="send a Telegram alert when status is warn or alert")
    psa.add_argument("--json", action="store_true", help="output the full report in JSON format")
    psa.set_defaults(func=cmd_security_audit)

    sub.add_parser(
        "health",
        help="output system health metrics in JSON format (database, queues, inbox)",
        description="Output system health metrics for databases, queues, and inbox in JSON format.",
    ).set_defaults(func=cmd_health)
    sub.add_parser(
        "liveness",
        help="check read-only database connections and schema versions in JSON format (degraded does not fail)",
        description="Check read-only database connections and schema versions across all themes in JSON format.",
    ).set_defaults(func=cmd_liveness)
    sub.add_parser(
        "migrate",
        help="initialize or upgrade database schema and verify schema version and lineage",
        description="Initialize or upgrade database schema and verify schema version and lineage across all themes.",
    ).set_defaults(func=cmd_migrate)
    sub.add_parser(
        "status",
        help="display operational status, database counts, provider settings, and background queue sizes",
        description="Display comprehensive operational status, database counts, provider settings, and background queue sizes.",
    ).set_defaults(func=cmd_status)
    sub.add_parser(
        "repo",
        help="display Git source repository metadata and remote URL",
        description="Print source Git repository metadata, branch, and remote URL.",
    ).set_defaults(func=cmd_repo)

    p_stats = sub.add_parser(
        "stats",
        help="display knowledge graph entity and relation counts",
        description="Display entity and relation counts for the specified theme or default knowledge base.",
    )
    p_stats.add_argument("-t", "--theme", default=None, help="target theme ID, sequence number, or label")
    p_stats.set_defaults(func=cmd_stats)

    # Providers management subcommand
    pprov = sub.add_parser(
        "providers",
        help="manage LLM and hyperscaler providers (WebUI-managed providers.json)",
        description="Manage AI providers configured in data/providers.json (Gemini, Mock).",
    )
    pprov_sub = pprov.add_subparsers(dest="provider_action")
    pprov_sub.add_parser(
        "list",
        help="list configured providers",
        description="List all configured AI providers and their status.",
    ).set_defaults(func=cmd_providers)
    pprov_sub.add_parser(
        "migrate",
        help="migrate .env provider settings to data/providers.json and comment out .env",
        description="Migrate provider credentials from .env into data/providers.json and safely comment out corresponding .env keys.",
    ).set_defaults(func=cmd_providers)
    pprov.set_defaults(func=cmd_providers)

    # Knowledge base management (design Section 5.3: "claire kb"; "claire theme" is for the theme collections)
    ptheme = sub.add_parser(
        "kb",
        help="manage knowledge bases",
        description="Manage the knowledge bases (partitions of claire.db): list, define, update, reset, delete.",
    )
    ptheme_sub = ptheme.add_subparsers(dest="theme_action")

    ptl = ptheme_sub.add_parser(
        "list",
        help="list registered themes and stats",
        description="List all registered themes, visibility, permissions, and statistics.",
    )
    ptl.add_argument("--json", action="store_true", help="output in JSON format")
    ptl.set_defaults(func=cmd_theme)

    ptd = ptheme_sub.add_parser(
        "define",
        help="define a new theme with next sequence directory",
        description="Register a new theme and provision isolated data storage directories.",
    )
    ptd.add_argument("--label", "-l", required=True, help="theme label (display name)")
    ptd.add_argument("--type", dest="knowledge_type", required=True, choices=("real", "fictional"), help="knowledge type of the shared knowledge base: real (the real world) or fictional (an invented world)")
    ptd.add_argument("--desc", "--description", default="", help="theme description (shown in WebUI and Telegram bot)")
    ptd_vis = ptd.add_mutually_exclusive_group()
    ptd_vis.add_argument("--public", dest="is_public", action="store_true", default=True, help="set theme as public (default)")
    ptd_vis.add_argument("--private", dest="is_public", action="store_false", help="set theme as private (blocks anonymous access)")
    ptd_pres = ptd.add_mutually_exclusive_group()
    ptd_pres.add_argument("--presentation", dest="presentation_enabled", action="store_true", default=False, help="enable presentation feature for this theme")
    ptd_pres.add_argument("--no-presentation", dest="presentation_enabled", action="store_false", help="disable presentation feature for this theme (default)")
    ptd.add_argument("--json", action="store_true", help="output newly created theme details in JSON format")
    ptd.set_defaults(func=cmd_theme)

    ptu = ptheme_sub.add_parser(
        "update",
        help="update theme label, description, visibility, or presentation",
        description="Update existing theme metadata, visibility, or presentation.",
    )
    ptu.add_argument("id", help="theme ID, sequence number, or label")
    ptu.add_argument("--label", "-l", default=None, help="new theme label")
    ptu.add_argument("--desc", "--description", default=None, help="new theme description")
    ptu_vis = ptu.add_mutually_exclusive_group()
    ptu_vis.add_argument("--public", dest="is_public", action="store_true", default=None, help="change theme visibility to public")
    ptu_vis.add_argument("--private", dest="is_public", action="store_false", default=None, help="change theme visibility to private (block anonymous access)")
    ptu_pres = ptu.add_mutually_exclusive_group()
    ptu_pres.add_argument("--presentation", dest="presentation_enabled", action="store_true", default=None, help="enable presentation feature for this theme")
    ptu_pres.add_argument("--no-presentation", dest="presentation_enabled", action="store_false", default=None, help="disable presentation feature for this theme")
    ptu.add_argument("--json", action="store_true", help="output updated theme details in JSON format")
    ptu.set_defaults(func=cmd_theme)

    ptdel = ptheme_sub.add_parser(
        "delete",
        help="delete theme from registry",
        description="Delete theme from registry (default: dry-run, --apply to execute). Note: default theme 0 cannot be deleted.",
    )
    ptdel.add_argument("id", help="theme ID, sequence number, or label to delete")
    ptdel.add_argument("--purge", action="store_true", help="also permanently delete the theme's documents and graph data")
    ptdel.add_argument("--apply", action="store_true", help="execute actual deletion (default: dry-run)")
    ptdel.add_argument("--yes", "-y", action="store_true", help="skip confirmation prompt (deletion still requires --apply)")
    ptdel.add_argument("--json", action="store_true", help="output deletion report in JSON format")
    ptdel.set_defaults(func=cmd_theme)

    ptres = ptheme_sub.add_parser(
        "reset",
        help="reset all data in a theme while preserving theme ID, URL, and metadata",
        description="Atomically reset and clear all documents, graph entities, and relations in a theme while preserving theme metadata (default: dry-run, --apply to execute).",
    )
    ptres.add_argument("id", help="theme ID, sequence number, or label to reset")
    ptres.add_argument("--apply", action="store_true", help="execute actual reset (default: dry-run)")
    ptres.add_argument("--yes", "-y", action="store_true", help="skip confirmation prompt (reset still requires --apply)")
    ptres.add_argument("--json", action="store_true", help="output reset report in JSON format")
    ptres.set_defaults(func=cmd_theme)

    ptheme.set_defaults(func=cmd_theme, theme_action="list")

    # Themes (design Section 13.4: "claire theme" for themes: list, run judgement, adjust)
    pthemes = sub.add_parser("theme", help="manage themes", description="Manage the themes (collections of knowledge bases with one subject): list, run the judgement, adjust.")
    pthemes_sub = pthemes.add_subparsers(dest="themes_action")
    pth_list = pthemes_sub.add_parser("list", help="list the themes", description="List each theme with its number, knowledge type, state, and count of knowledge bases.")
    pth_list.add_argument("--json", action="store_true", help="output in JSON format")
    pthemes_sub.add_parser("judge", help="run the subject judgement now", description="Compute the signatures, the themes, and the memberships now. Admin adjustments stay.")
    pth_rename = pthemes_sub.add_parser("rename", help="set and lock the label of a theme", description="Set the label of a theme. The judgement does not change a locked label.")
    pth_rename.add_argument("theme", help="theme number")
    pth_rename.add_argument("label", help="new label")
    pth_unlock = pthemes_sub.add_parser("unlock", help="give the label back to the judgement", description="Remove the lock of the label. The next judgement sets the label.")
    pth_unlock.add_argument("theme", help="theme number")
    for name, text in (("pin", "pin a knowledge base to a theme"), ("exclude", "exclude a knowledge base from a theme"), ("free", "remove the pin or the exclusion of a knowledge base")):
        pth_member = pthemes_sub.add_parser(name, help=text, description=f"Adjust a membership: {text}.")
        pth_member.add_argument("theme", help="theme number")
        pth_member.add_argument("kb", help="knowledge base number, ID, or label")
    pth_merge = pthemes_sub.add_parser("merge", help="merge a theme into another theme", description="Merge a theme into another theme of the same knowledge type. The members are pinned to the other theme.")
    pth_merge.add_argument("theme", help="number of the theme that goes")
    pth_merge.add_argument("--into", required=True, help="number of the theme that stays")
    pthemes.set_defaults(func=cmd_themes, themes_action="list")

    # Contributions of the admin account (design Sections 8.6, 9.1, 9.2, 9.9)
    pcontrib = sub.add_parser("contribute", help="contribute documents to shared knowledge bases and themes", description="Contribute documents of the personal knowledge base of the admin account to themes and to shared knowledge bases. Show the reputation. Set the automatic rule and the flag \"never contribute\".")
    pcontrib_sub = pcontrib.add_subparsers(dest="contribute_action", required=True)
    pct_submit = pcontrib_sub.add_parser("submit", help="contribute documents to themes", description="Contribute documents of the personal knowledge base to the shared knowledge bases of a theme. Without the option --theme, the theme match of each document selects the theme.")
    pct_submit.add_argument("documents", nargs="+", metavar="document", help="document ID in the personal knowledge base")
    pct_submit.add_argument("--theme", help="theme number (default: the theme match of each document)")
    pct_submit.add_argument("--json", action="store_true", help="output in JSON format")
    pct_direct = pcontrib_sub.add_parser("direct", help="contribute one document to a shared knowledge base", description="Contribute one document of the personal knowledge base directly to one shared knowledge base.")
    pct_direct.add_argument("kb", help="number of the shared knowledge base")
    pct_direct.add_argument("document", help="document ID in the personal knowledge base")
    pct_direct.add_argument("--json", action="store_true", help="output in JSON format")
    pct_list = pcontrib_sub.add_parser("list", help="list the contributions of the admin account", description="List each contribution of the admin account, the newest first: number, state, origin, approval, shared knowledge base, source document, title.")
    pct_list.add_argument("--origin", choices=("direct", "bulk", "auto", "curation", "fork", "migration"), help="show only the contributions with this origin (default: each origin)")
    pct_list.add_argument("--json", action="store_true", help="output in JSON format")
    pct_withdraw = pcontrib_sub.add_parser("withdraw", help="withdraw a contribution that is not approved", description="Withdraw one contribution of the admin account while it is not approved. The copy is deleted from the shared knowledge base.")
    pct_withdraw.add_argument("contribution", help="contribution number")
    pct_reputation = pcontrib_sub.add_parser("reputation", help="show the reputation of the admin account", description="Compute and show the reputation: the level, the approval rate, and the limits.")
    pct_reputation.add_argument("--json", action="store_true", help="output in JSON format")
    pct_rule = pcontrib_sub.add_parser("rule", help="show or set the automatic rule", description="Show or set the automatic rule of the admin account. The rule sends the documents that fit to shared knowledge bases without a request.")
    pct_rule_sub = pct_rule.add_subparsers(dest="rule_action", required=True)
    pct_rule_show = pct_rule_sub.add_parser("show", help="show the automatic rule", description="Show the automatic rule and the switch of the server.")
    pct_rule_show.add_argument("--json", action="store_true", help="output in JSON format")
    pct_rule_set = pct_rule_sub.add_parser("set", help="set the automatic rule (default: dry run)", description="Set the automatic rule. Without the option --apply, the command prints the documents that the rule sends now to each target and changes nothing.")
    pct_rule_set.add_argument("--state", required=True, choices=("active", "paused"), help="state of the rule")
    pct_rule_set.add_argument("--seed", action="append", help="seed entity in TYPE:NAME form from the personal knowledge base (repeatable)")
    pct_rule_set.add_argument("--exclude", action="append", help="shared knowledge base number to exclude (repeatable)")
    pct_rule_set.add_argument("--memberships", default="off", choices=("on", "off"), help="send to the shared knowledge bases where the account is an active member")
    pct_rule_set.add_argument("--mutual", default="off", choices=("on", "off"), help="send to the shared knowledge bases that a mutual collaborator founded")
    pct_rule_set.add_argument("--uploads", default="off", choices=("on", "off"), help="include the documents from uploaded files")
    pct_rule_themes = pct_rule_set.add_mutually_exclusive_group(required=False)
    pct_rule_themes.add_argument("--theme", action="append", help="number of a theme whose shared knowledge bases are targets (give the option again for each theme)")
    pct_rule_themes.add_argument("--no-themes", action="store_true", help="the rule follows no theme")
    pct_rule_set.add_argument("--apply", action="store_true", help="set the rule and run it (default: dry run)")
    pct_rule_set.add_argument("--json", action="store_true", help="output in JSON format")
    pct_blocks = pcontrib_sub.add_parser("blocks", help="list the documents with the flag \"never contribute\"", description="List the documents of the personal knowledge base that have the flag \"never contribute\".")
    pct_blocks.add_argument("--json", action="store_true", help="output in JSON format")
    for name, text in (("block", "set the flag \"never contribute\" of a document"), ("unblock", "remove the flag \"never contribute\" of a document")):
        pct_block = pcontrib_sub.add_parser(name, help=text, description=f"The automatic rule does not send a document that has the flag: {text}.")
        pct_block.add_argument("document", help="document ID in the personal knowledge base")
        pct_block.add_argument("--json", action="store_true", help="output in JSON format")
    pcontrib.set_defaults(func=cmd_contribute)
    sub.add_parser(
        "bot",
        help="run Telegram long-polling bot daemon",
        description="Start the Telegram long-polling bot daemon for ingesting, querying, and managing documents.",
    ).set_defaults(func=cmd_bot)
    sub.add_parser(
        "serve-api",
        help="run ASGI HTTP web service and REST API daemon",
        description="Start the Uvicorn ASGI server hosting the WebUI, REST API, and webhook endpoints.",
    ).set_defaults(func=cmd_serve_api)

    ppres = sub.add_parser(
        "presentation",
        help="manage and render Asciidoctor reveal.js slide presentations",
        description="Author, compile, inspect, and batch render Asciidoctor reveal.js HTML slide presentations.",
    )
    ppres_sub = ppres.add_subparsers(dest="action", required=True)

    ppres_compose = ppres_sub.add_parser(
        "compose",
        help="author presentation AsciiDoc slides and speaker notes via LLM",
        description="Call LLM to author presentation AsciiDoc slides and speaker notes from document content.",
    )
    ppres_compose.add_argument("target", nargs="?", default="", help="target document ID, share link/token, URL, or search keyword")
    ppres_compose.add_argument("--doc-id", dest="doc_id_flag", default="", help="document ID (alias for target)")
    ppres_compose.add_argument("--focus", default=None, help="presentation focus topic or perspective guidance")
    ppres_compose.add_argument("--slide-budget", type=int, default=10, help="target slide count budget (default: 10)")
    ppres_compose.add_argument("--theme", default="night", help="reveal.js slide theme (default: night)")
    ppres_compose.add_argument("--transition", default="slide", help="slide transition effect (default: slide)")
    ppres_compose.add_argument("--no-compile", action="store_true", help="author AsciiDoc slides only; skip HTML compilation")
    ppres_compose.add_argument("-t", "--theme-id", default=None, dest="theme_context", help="target theme ID, sequence number, or label")
    ppres_compose.add_argument("--json", action="store_true", help="output presentation authoring result in JSON format")
    ppres_compose.set_defaults(func=cmd_presentation)

    ppres_compile = ppres_sub.add_parser(
        "compile",
        help="compile authored presentation AsciiDoc into reveal.js HTML",
        description="Compile authored presentation AsciiDoc into interactive reveal.js HTML immediately.",
    )
    ppres_compile.add_argument("target", nargs="?", default="", help="target document ID, share link/token, URL, or search keyword")
    ppres_compile.add_argument("--doc-id", dest="doc_id_flag", default="", help="document ID (alias for target)")
    ppres_compile.add_argument("--theme", default="night", help="reveal.js slide theme (default: night)")
    ppres_compile.add_argument("--transition", default="slide", help="slide transition effect (default: slide)")
    ppres_compile.add_argument("-f", "--force", action="store_true", help="force recompilation, ignoring existing HTML cache")
    ppres_compile.add_argument("-t", "--theme-id", default=None, dest="theme_context", help="target theme ID, sequence number, or label")
    ppres_compile.add_argument("--json", action="store_true", help="output compilation result in JSON format")
    ppres_compile.set_defaults(func=cmd_presentation)

    ppres_show = ppres_sub.add_parser(
        "show-adoc",
        aliases=["view-adoc"],
        help="display authored presentation AsciiDoc source",
        description="Display authored presentation AsciiDoc source text for the specified document.",
    )
    ppres_show.add_argument("target", nargs="?", default="", help="target document ID, share link/token, URL, or search keyword")
    ppres_show.add_argument("--doc-id", dest="doc_id_flag", default="", help="document ID (alias for target)")
    ppres_show.add_argument("-t", "--theme-id", default=None, dest="theme_context", help="target theme ID, sequence number, or label")
    ppres_show.add_argument("--json", action="store_true", help="output AsciiDoc source in JSON format")
    ppres_show.set_defaults(func=cmd_presentation)

    ppres_gen = ppres_sub.add_parser(
        "generate",
        aliases=["render"],
        help="generate presentation (author if missing, then compile)",
        description="Generate presentation for document: authors AsciiDoc if missing, then compiles into reveal.js HTML.",
    )
    ppres_gen.add_argument("target", nargs="?", default="", help="target document ID, share link/token, URL, or search keyword")
    ppres_gen.add_argument("--doc-id", dest="doc_id_flag", default="", help="document ID (alias for target)")
    ppres_gen.add_argument("--focus", default=None, help="presentation focus topic or perspective guidance")
    ppres_gen.add_argument("--slide-budget", type=int, default=10, help="target slide count budget (default: 10)")
    ppres_gen.add_argument("--all", action="store_true", help="batch generate presentations for all documents with content")
    ppres_gen.add_argument("--theme", default="night", help="reveal.js slide theme (default: night)")
    ppres_gen.add_argument("--transition", default="slide", help="slide transition effect (default: slide)")
    ppres_gen.add_argument("-f", "--force", action="store_true", help="force regeneration and recompilation, ignoring existing cache")
    ppres_gen.add_argument("--limit", type=int, default=0, help="limit number of documents in batch generation (0 = unlimited)")
    ppres_gen.add_argument("-t", "--theme-id", default=None, dest="theme_context", help="target theme ID, sequence number, or label")
    ppres_gen.add_argument("--json", action="store_true", help="output generation result in JSON format")
    ppres_gen.set_defaults(func=cmd_presentation)

    ppres_status = ppres_sub.add_parser(
        "status",
        help="check presentation authoring and compilation status for document",
        description="Check whether presentation AsciiDoc and reveal.js HTML have been authored and compiled.",
    )
    ppres_status.add_argument("target", nargs="?", default="", help="target document ID, share link/token, URL, or search keyword")
    ppres_status.add_argument("--doc-id", dest="doc_id_flag", default="", help="document ID (alias for target)")
    ppres_status.add_argument("-t", "--theme-id", default=None, dest="theme_context", help="target theme ID, sequence number, or label")
    ppres_status.add_argument("--json", action="store_true", help="output status in JSON format")
    ppres_status.set_defaults(func=cmd_presentation)

    ppres_recompile = ppres_sub.add_parser(
        "recompile",
        help="batch recompile all presentations to reveal.js HTML",
        description="Batch recompile all existing presentation AsciiDoc files into reveal.js HTML.",
    )
    ppres_recompile.add_argument("--all", action="store_true", default=True, help="recompile all presentations across documents (default: true)")
    ppres_recompile.add_argument("--theme", default="night", help="reveal.js slide theme (default: night)")
    ppres_recompile.add_argument("--limit", type=int, default=0, help="limit number of documents to process (0 = unlimited)")
    ppres_recompile.add_argument("-t", "--theme-id", default=None, dest="theme_context", help="target theme ID, sequence number, or label")
    ppres_recompile.add_argument("--json", action="store_true", help="output recompile summary in JSON format")
    ppres_recompile.set_defaults(func=cmd_presentation)

    ppres_doctor = ppres_sub.add_parser(
        "doctor",
        help="check Asciidoctor and reveal.js toolchain installation",
        description="Check availability and executable path for Asciidoctor and reveal.js toolchain.",
    )
    ppres_doctor.add_argument("--json", action="store_true", help="output toolchain status in JSON format")
    ppres_doctor.set_defaults(func=cmd_presentation)

    pr = sub.add_parser(
        "replay-failed",
        help="re-ingest raw_inbox rows with status=error",
        description="Re-ingest inbox rows whose status is error, reprocessing them through the ingestion pipeline.",
    )
    pr.add_argument("--limit", type=int, default=0, help="maximum inbox items to re-ingest (0 = all)")
    pr.add_argument(
        "--include-failed",
        "--all",
        dest="include_failed",
        action="store_true",
        help="include permanently failed (status=failed) inbox items as well",
    )
    pr.set_defaults(func=cmd_replay_failed)

    prc = sub.add_parser(
        "recover-run",
        help="auto-recover due error inbox once (gated, backoff)",
        description="Process due error inbox items once using exponential backoff gating.",
    )
    prc.add_argument("--limit", type=int, default=0, help="maximum items to recover (0 = all due items)")
    prc.add_argument("--max-attempts", type=int, default=5, help="maximum retry attempts before marking permanently failed (default: 5)")
    prc.add_argument("--base-delay", type=float, default=300.0, help="base delay in seconds for exponential backoff (default: 300.0)")
    prc.set_defaults(func=cmd_recover_run)

    prl = sub.add_parser(
        "recover-loop",
        help="run continuous auto-recovery loop for error inbox (daemon)",
        description="Run continuous auto-recovery daemon loop for error inbox on a scheduled interval.",
    )
    prl.add_argument("--interval", type=int, default=600, help="interval in seconds between recovery cycles (default: 600, minimum: 60)")
    prl.add_argument("--batch", type=int, default=5, help="maximum items to process per cycle (default: 5)")
    prl.add_argument("--max-attempts", type=int, default=5, help="maximum retry attempts before marking permanently failed (default: 5)")
    prl.add_argument("--base-delay", type=float, default=300.0, help="base delay in seconds for exponential backoff (default: 300.0)")
    prl.set_defaults(func=cmd_recover_loop)

    pm = sub.add_parser(
        "refresh-mark",
        help="queue thin or host-specific documents for re-scraping",
        description="Queue documents meeting criteria (e.g. short length, host filter) into refresh_queue for re-scraping.",
    )
    pm.add_argument("--max-len", type=int, default=300, help="character length threshold below which documents are targeted (default: 300)")
    pm.add_argument("--host", default=None, help="target only documents matching specific host (e.g. discuss.pytorch.kr)")
    pm.add_argument("--include-partial", action="store_true", help="include partial documents (e.g. legacy x.com posts) in refresh queue")
    pm.add_argument("--reason", default="thin", help="reason recorded in refresh queue (default: thin)")
    pm.set_defaults(func=cmd_refresh_mark)

    prr = sub.add_parser(
        "refresh-run",
        help="process queued refresh items once",
        description="Process pending items in refresh_queue once, re-fetching content and updating documents.",
    )
    prr.add_argument("--limit", type=int, default=0, help="maximum items to process (0 = all pending)")
    prr.set_defaults(func=cmd_refresh_run)

    pl = sub.add_parser(
        "refresh-loop",
        help="run continuous document refresh loop on interval (daemon)",
        description="Run continuous daemon loop processing queued refresh items on a scheduled interval.",
    )
    pl.add_argument("--interval", type=int, default=3600, help="interval in seconds between refresh cycles (default: 3600, minimum: 60)")
    pl.add_argument("--batch", type=int, default=5, help="maximum items to process per cycle (default: 5)")
    pl.set_defaults(func=cmd_refresh_loop)

    pxr = sub.add_parser(
        "expand-run",
        help="process queued link expansion items once",
        description="Process pending items in expand_queue once, fetching and ingesting the links that automatic expansion selects.",
    )
    pxr.add_argument("--limit", type=int, default=0, help="maximum items to process (0 = all pending)")
    pxr.set_defaults(func=cmd_expand_run)

    pxl = sub.add_parser(
        "expand-loop",
        help="run continuous link expansion loop on interval (daemon)",
        description="Run continuous daemon loop processing queued link expansions on a scheduled interval.",
    )
    pxl.add_argument("--interval", type=int, default=900, help="interval in seconds between expansion cycles (default: 900, minimum: 60)")
    pxl.add_argument("--batch", type=int, default=3, help="maximum items to process per cycle (default: 3)")
    pxl.set_defaults(func=cmd_expand_loop)

    pxs = sub.add_parser(
        "expand-shadow",
        help="read the shadow records of the same-subject source merge and their evaluation",
        description="Read the records that automatic expansion writes when the same-subject source merge is in the mode 'shadow'. 'list' shows the records, and 'report' compares the model judgement with the human verdicts (precision, recall, accuracy). The command does not change data: the server administrator gives the verdicts in the WebUI (/admin/limits).",
    )
    pxs_sub = pxs.add_subparsers(dest="shadow_action", required=True)
    pxs_list = pxs_sub.add_parser("list", help="show the records, the newest first")
    pxs_list.add_argument("-t", "--theme", default=None, help="target theme ID, sequence number, or label (default: all themes)")
    pxs_list.add_argument("--limit", type=int, default=50, help="maximum records to show (0 = all, default: 50)")
    pxs_list.add_argument("--pending", action="store_true", help="show only the records without a verdict")
    pxs_list.add_argument("--json", action="store_true", help="output the summary and the records in JSON format")
    pxs_report = pxs_sub.add_parser("report", help="compare the model judgement with the human verdicts")
    pxs_report.add_argument("-t", "--theme", default=None, help="target theme ID, sequence number, or label (default: all themes)")
    pxs_report.add_argument("--json", action="store_true", help="output the report in JSON format")
    pxs.set_defaults(func=cmd_expand_shadow)

    ppr = sub.add_parser(
        "pair-review",
        help="read the entity pair review queue and the routine Jev evaluation report",
        description="Read the entity pair review: the queue of Jev shadow pairs (schema v38) and the report that compares Jev, the LLM judge, and the pre-label with the consensus of the verdicts of people. The command does not change data: people give the verdicts through the API (/api/me/pair-review).",
    )
    ppr_sub = ppr.add_subparsers(dest="pair_action", required=True)
    ppr_list = ppr_sub.add_parser("list", help="show the items, the newest first")
    ppr_list.add_argument("-t", "--theme", default=None, help="target theme ID, sequence number, or label (default: all themes)")
    ppr_list.add_argument("--limit", type=int, default=50, help="maximum items to show (0 = all, default: 50)")
    ppr_list.add_argument("--json", action="store_true", help="output the items in JSON format")
    ppr_report = ppr_sub.add_parser("report", help="show the routine evaluation report")
    ppr_report.add_argument("-t", "--theme", default=None, help="target theme ID, sequence number, or label (default: all themes)")
    ppr_report.add_argument("--json", action="store_true", help="output the report in JSON format")
    ppr.set_defaults(func=cmd_pair_review)

    pac = sub.add_parser(
        "alias-correction",
        help="find suspect aliases of entities and correct them",
        description="Alias correction (ALIAS_CORRECTION_DESIGN.md): find aliases that can name a different thing (name collision, shared alias, version alias), show the cases, and apply, reject, roll back, or confirm an action. Only the command sweep calls a model (Gemini Decisions). The commands act as the administrator account.",
    )
    pac_sub = pac.add_subparsers(dest="ac_action", required=True)
    pac_scan = pac_sub.add_parser("scan", help="run Detect and count the suspect aliases", description="Run Detect on each entity of the knowledge base and print the counts of the suspect aliases for each class. This makes no change. With --record, each new suspect alias becomes an open case. No model call; the graph does not change.")
    pac_scan.add_argument("-t", "--theme", default=None, help="target theme ID, sequence number, or label (default: all knowledge bases)")
    pac_scan.add_argument("--record", action="store_true", help="make an open case for each new suspect alias")
    pac_scan.add_argument("--json", action="store_true", help="output the counts in JSON format")
    pac_sweep = pac_sub.add_parser("sweep", help="ask Gemini Decisions about the open cases (one sweep)", description="Run one sweep: Detect records the new cases, then each open case that has no answer gets one request to Gemini Decisions (gemini-decision-1) with the server Gemini key, and Route makes a proposal. An action class with the role auto is applied while its required streak holds. At most 100 requests a minute; no retry in the same sweep.")
    pac_sweep_scope = pac_sweep.add_mutually_exclusive_group(required=True)
    pac_sweep_scope.add_argument("-t", "--theme", default=None, help="target theme ID, sequence number, or label")
    pac_sweep_scope.add_argument("--all", action="store_true", help="sweep all knowledge bases")
    pac_sweep.add_argument("--limit", type=int, default=None, help="maximum requests in this sweep (default: no limit)")
    pac_sweep.add_argument("--json", action="store_true", help="output the result in JSON format")
    pac_report = pac_sub.add_parser("report", help="show the labels, the streak, and the engine counts", description="Show the report of the alias correction: for each action class and model the streak, the required streak, the labels, and the precision with the 95% Wilson lower bound; then the proposals, the engine status counts, and the tokens.")
    pac_report.add_argument("--json", action="store_true", help="output the report in JSON format")
    pac_list = pac_sub.add_parser("list", help="show the cases, the newest first", description="Show the alias correction cases, the newest first.")
    pac_list.add_argument("-t", "--theme", default=None, help="target theme ID, sequence number, or label (default: all knowledge bases)")
    pac_list.add_argument("--status", default=None, help="show only the cases with this status (for example open, applied, rolled_back)")
    pac_list.add_argument("--class", dest="case_class", default=None, choices=["name_collision", "shared_alias", "version_alias"], help="show only the cases of this class")
    pac_list.add_argument("--limit", type=int, default=50, help="maximum cases to show (0 = all, default: 50)")
    pac_list.add_argument("--json", action="store_true", help="output the cases in JSON format")
    pac_show = pac_sub.add_parser("show", help="show one case with its actions and verdicts", description="Show one case: the alias, the holder, the other entities, the actions, and the verdicts.")
    pac_show.add_argument("case", type=int, help="case ID")
    pac_show.add_argument("--json", action="store_true", help="output the case in JSON format")
    pac_apply = pac_sub.add_parser("apply", help="apply an action to an open case", description="Apply an action to an open case: remove the alias, move it to another entity (--to), exclude a refused alias, or admit a refused alias. Then verify the result; a problem rolls the action back.")
    pac_apply.add_argument("case", type=int, help="case ID")
    pac_apply.add_argument("--action", required=True, choices=["remove", "move", "exclude", "admit"], help="the action")
    pac_apply.add_argument("--to", default=None, help="target entity ID of a move")
    pac_apply.add_argument("--json", action="store_true", help="output the result in JSON format")
    pac_reject = pac_sub.add_parser("reject", help="reject an open case", description="Close an open case as rejected. The alias does not change.")
    pac_reject.add_argument("case", type=int, help="case ID")
    pac_reject.add_argument("--json", action="store_true", help="output the result in JSON format")
    pac_rollback = pac_sub.add_parser("rollback", help="roll back one action", description="Roll back one action: restore the alias, and remove the exclusion of the action. A removed alias comes back only when a remaining source of the entity gave it.")
    pac_rollback.add_argument("action_id", type=int, help="action ID")
    pac_rollback.add_argument("--json", action="store_true", help="output the result in JSON format")
    pac_confirm = pac_sub.add_parser("confirm", help="confirm one action of another actor", description="Record the verdict confirm on the case of an action (a correct label of an automatic correction). You cannot confirm your own action.")
    pac_confirm.add_argument("action_id", type=int, help="action ID")
    pac_confirm.add_argument("--json", action="store_true", help="output the result in JSON format")
    pac.set_defaults(func=cmd_alias_correction)

    pi = sub.add_parser(
        "ingest",
        help="ingest a single document payload (URL, text, or file path)",
        description="Ingest a single document payload from a URL, raw text, or local file, and extract knowledge graph.",
    )
    pi.add_argument("payload", help="URL, plain text, or local file path to ingest")
    pi.add_argument("--full", "--full-content", "--no-truncate", action="store_true", dest="full_content", default=True,
                    help="ingest full content without character limit (lossless ingestion, default)")
    pi.add_argument("--standard", "--truncate", action="store_false", dest="full_content",
                    help="truncate content to configured character limits instead of full-content ingestion")
    pi.add_argument("--effort", "-e", choices=["none", "minimal", "low", "medium", "high", "xhigh", "max"], default=None,
                    help="LLM reasoning effort level (validated against active provider capabilities)")
    pi.add_argument("--expand", action="store_true",
                    help="queue the document for link expansion")
    pi.add_argument("--no-expand", action="store_true",
                    help="do not use link expansion for this document")
    pi.add_argument("--format", choices=["adoc"], default=None,
                    help="detail render format (adoc only, RD23)")
    pi.add_argument("--extraction-mode", choices=["provider", "client"], default=None, help="provider: the server API extracts at once; client: the source waits in the queue for an agent plugin (default: provider when the account has an API, else client)")
    pi.add_argument("--rendition", action="append", choices=["concise", "academic"], default=[], dest="renditions",
                    help="also make this rendition besides the standard rendition (repeat the option for more; each costs one model call)")
    pi.add_argument("-t", "--theme", default=None, help="target theme ID, sequence number, or label (default: default knowledge base)")
    pi.set_defaults(func=cmd_ingest)

    pri = sub.add_parser(
        "reingest",
        help="re-ingest a document (URL, doc-id, share link, or text), refetching source and recreating knowledge graph and details (default: dry-run, requires --apply)",
        description="Re-ingest an existing or new document: refetch source, re-extract entities/relations, recompute embeddings, and update summary/detail.",
    )
    pri.add_argument("target", nargs="?", default=None, help="target document ID, URL, permalink (/silvercord/token), or payload to re-ingest")
    pri.add_argument("-t", "--theme", default=None, help="target theme ID, sequence number, or label")
    pri.add_argument("--doc-id", default=None, help="specific document ID to re-ingest")
    pri.add_argument("--url", default=None, help="specific URL to re-ingest")
    pri.add_argument("--full", "--full-content", "--no-truncate", action="store_true", dest="full_content", default=True,
                     help="re-ingest full content without character limit (lossless ingestion, default)")
    pri.add_argument("--standard", "--truncate", action="store_false", dest="full_content",
                     help="truncate content to configured character limits instead of full-content ingestion")
    pri.add_argument("--effort", "-e", choices=["none", "minimal", "low", "medium", "high", "xhigh", "max"], default=None,
                     help="LLM reasoning effort level (validated against active provider capabilities)")
    pri.add_argument("--format", choices=["adoc"], default=None,
                     help="detail render format (adoc only, RD23)")
    pri.add_argument("--expand", action="store_true", help="queue the document for link expansion")
    pri.add_argument("--no-expand", action="store_true", help="do not use link expansion for this document")
    pri.add_argument("--untombstone", action="store_true",
                     help="lift and delete tombstone registry if target was previously purged, unblocking re-ingestion")
    pri.add_argument("--extraction-mode", choices=["provider", "client"], default=None, help="provider: the server API extracts again; client: the source waits in the queue for an agent plugin (default: provider when the account has an API, else client)")
    pri.add_argument("--apply", action="store_true", help="execute actual re-ingest operation (default: dry-run inspection)")
    pri.add_argument("--dry-run", action="store_true", help="simulate re-ingest inspection without modifying database (default)")
    pri.add_argument("--yes", "-y", action="store_true", help="confirm re-ingest operation without interactive prompt")
    pri.add_argument("--json", action="store_true", help="output result in JSON format")
    pri.set_defaults(func=cmd_reingest)

    ps = sub.add_parser(
        "search",
        help="hybrid search (BM25 FTS + vector embeddings) with LLM summary",
        description="Perform hybrid search across knowledge base and generate an LLM synthesis summary with citations.",
    )
    ps.add_argument("query", help="keyword(s) or question")
    ps.add_argument("--limit", type=int, default=8, help="maximum search results to retrieve (default: 8)")
    ps.add_argument("--no-summary", action="store_true", help="skip LLM summary and return matched entities and documents directly")
    ps.add_argument("-t", "--theme", default=None, help="target theme ID, sequence number, or label (default: default knowledge base)")
    ps.set_defaults(func=cmd_search)

    pre = sub.add_parser(
        "reextract",
        help="re-extract all documents from stored raw text to update knowledge graph",
        description="Re-extract entities and relations from stored raw text to apply updated extraction prompts and ontology models.",
    )
    pre.add_argument("--no-rebuild", action="store_true",
                     help="merge into existing graph without wiping/resetting first")
    pre.add_argument("--tables", "--has-tables", action="store_true", dest="tables",
                     help="re-extract only documents that contain Markdown, AsciiDoc, or HTML tables")
    pre.add_argument("--limit", type=int, default=0, help="maximum documents to re-extract (0 = all)")
    pre.add_argument("--format", choices=["adoc"], default=None,
                     help="detail render format (adoc only, RD23)")
    pre.set_defaults(func=cmd_reextract)

    pbd = sub.add_parser(
        "backfill-detail",
        help="fill Korean readable detail for documents missing it or containing tables (non-destructive)",
        description="Fill Korean readable detail text for documents missing detail or containing tables without modifying knowledge graph.",
    )
    pbd.add_argument("--limit", type=int, default=0, help="maximum documents to process (0 = all)")
    pbd.add_argument("--force", "-f", action="store_true", help="regenerate detail even if already present")
    pbd.add_argument("--tables", "--has-tables", action="store_true", dest="tables",
                     help="backfill/regenerate only documents containing tables")
    pbd.add_argument("--format", choices=["adoc"], default=None,
                     help="detail render format (adoc only, RD23)")
    pbd.set_defaults(func=cmd_backfill_detail)

    pbs = sub.add_parser(
        "backfill-summary",
        help="fill missing summaries in extractions (non-destructive)",
        description="Fill missing summaries in extraction records without modifying knowledge graph.",
    )
    pbs.add_argument("--limit", type=int, default=0, help="maximum documents to process (0 = all)")
    pbs.set_defaults(func=cmd_backfill_summary)

    prep = sub.add_parser(
        "reprocess",
        help="unified reprocess engine for summary, detail, graph, format, and metadata (default: dry-run, requires --apply)",
        description="Unified reprocess engine: selectively regenerate summary, detail, knowledge graph, format, or metadata.",
    )
    prep.add_argument("target", nargs="?", default=None,
                      help="document ID, share token, URL, or permalink (/silvercord/token)")
    prep.add_argument("-c", "--component", choices=["all", "summary", "detail", "graph", "format"], default="all",
                      help="component to reprocess: all, summary, detail, graph, format (default: all)")
    prep.add_argument("-s", "--scope", choices=["all", "missing", "corrupted", "tables"], default="all",
                      help="scope of documents to target: all, missing only, corrupted syntax, or with tables (default: all)")
    prep.add_argument("--token", default=None, help="specific share token")
    prep.add_argument("--doc-id", default=None, help="specific document ID")
    prep_refetch = prep.add_mutually_exclusive_group()
    prep_refetch.add_argument("--refetch", action="store_true",
                              help="re-fetch document content with raw_char_budget limit before reprocessing")
    prep_refetch.add_argument("--refetch-full", action="store_true",
                              help="re-fetch full document content without character limit before reprocessing")
    prep.add_argument("--apply", action="store_true", help="execute LLM reprocessing and overwrite database (default: dry-run)")
    prep.add_argument("--force", "-f", action="store_true", help="force overwrite even if target components are already up-to-date")
    prep.add_argument("--dry-run", action="store_true", help="simulate inspection without modifying database (default)")
    prep.add_argument("--effort", default=None, help="LLM reasoning effort level (e.g. low, medium, high)")
    prep.add_argument("--format", choices=["adoc"], default=None, help="detail render format (adoc only, RD23)")
    prep.add_argument("--model", default=None, help="target only documents extracted with this model")
    prep.add_argument("--exclude-model", default=None, help="target documents whose recorded model differs from this model")
    prep.add_argument("--since", default=None, help="target only documents extracted at or after this time: Unix seconds, or an ISO 8601 date or time (a value without an offset is UTC)")
    prep.add_argument("--all-themes", action="store_true", help="scan and regenerate across all personal knowledge bases")
    prep.add_argument("--json", action="store_true", help="output result in JSON format")
    prep.add_argument("-t", "--theme", default=None, help="target theme ID, sequence number, or label")
    prep.set_defaults(func=cmd_reprocess)

    preg = sub.add_parser(
        "regenerate",
        aliases=["doc-regenerate", "regenerate-doc", "regen"],
        help="selectively regenerate document summary, detail, or graph (default: dry-run, requires --apply)",
        description="Selectively regenerate document summary, readable detail text, or graph nodes/edges using LLM.",
    )
    preg.add_argument("target", nargs="?", default=None,
                      help="document ID, share token, URL, or permalink (/silvercord/token)")
    preg.add_argument("--token", default=None, help="specific share token")
    preg.add_argument("--doc-id", default=None, help="specific document ID")
    preg.add_argument("-c", "--component", choices=["all", "summary", "detail", "graph", "graph-only", "format"], default=None,
                      help="component to regenerate: all, summary, detail, graph, graph-only, format")
    preg.add_argument("--summary", action="store_true", help="regenerate summary only (default if no component specified)")
    preg.add_argument("--detail", action="store_true", help="regenerate readable detail text only")
    preg.add_argument("--renditions", action="store_true", help="also regenerate existing additional renditions when regenerating detail")
    preg.add_argument("--graph", action="store_true", help="re-extract entities and relations, updating knowledge graph")
    preg.add_argument("--graph-only", action="store_true", help="re-extract entities and relations only while keeping stored summary, detail, and renditions")
    preg.add_argument("--reset-graph", action="store_true", help="reset graph tables in target KB and rebuild oldest-first (requires --kb or -t/--theme)")
    preg.add_argument("--all", action="store_true", help="regenerate all components (summary, detail, graph nodes)")
    preg.add_argument("--corrupted", action="store_true",
                      help="automatically scan and target all documents with corrupted AsciiDoc syntax in summary")
    preg.add_argument("--missing", "--missing-summary", action="store_true", dest="missing_summary",
                      help="automatically scan and target all documents with missing summary in database")
    preg.add_argument("--tables", "--has-tables", action="store_true", dest="tables",
                      help="automatically scan and target all documents containing Markdown, AsciiDoc, or HTML tables")
    preg.add_argument("--contradictions", action="store_true",
                      help="automatically scan and target documents backing active TBox contradictions or schema mismatches")
    preg.add_argument("--shared-kb-sources", default=None,
                      help="target root personal KB documents contributed to this shared KB (18-digit number, internal ID, or label)")
    preg.add_argument("--model", default=None, help="target only documents extracted with this model")
    preg.add_argument("--exclude-model", default=None, help="target documents whose recorded model differs from this model")
    preg.add_argument("--since", default=None, help="target only documents extracted at or after this time: Unix seconds, or an ISO 8601 date or time (a value without an offset is UTC)")
    preg.add_argument("--all-themes", action="store_true", help="scan and regenerate across all personal knowledge bases")
    preg_refetch = preg.add_mutually_exclusive_group()
    preg_refetch.add_argument("--refetch", action="store_true",
                              help="re-fetch document content with raw_char_budget limit before regenerating")
    preg_refetch.add_argument("--refetch-full", action="store_true",
                              help="re-fetch full document content without character limit before regenerating")
    preg.add_argument("--apply", action="store_true", help="execute LLM regeneration and overwrite database (default: dry-run)")
    preg.add_argument("--force", "-f", action="store_true", help="force overwrite even if target components are already up-to-date")
    preg.add_argument("--dry-run", action="store_true", help="simulate inspection without modifying database (default)")
    preg.add_argument("--yes", "-y", action="store_true", help="confirm regeneration operation without interactive prompt")
    preg.add_argument("--effort", default=None, help="LLM reasoning effort level (e.g. low, medium, high)")
    preg.add_argument("--format", choices=["adoc"], default=None, help="detail render format (adoc only, RD23)")
    preg.add_argument("--json", action="store_true", help="output result in JSON format")
    preg.add_argument("--kb", default=None, help="target knowledge base ('personal', 18-digit number, internal ID, or label)")
    preg.add_argument("-t", "--theme", default=None, help="target theme ID, sequence number, or label")
    preg.set_defaults(func=cmd_regenerate)

    # Worldview judgement of documents that are not judged (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 14).
    pjw = sub.add_parser(
        "judge-worldview",
        help="judge the worldview (real or fictional) of documents of a personal knowledge base that are not judged",
        description="Judge the units of the stored extraction of a document that have no worldview, with one call to the server provider for each document. No text changes. A document whose extraction has a worldview gets no provider call. The server never starts this by itself.",
    )
    pjw.add_argument("doc_id", nargs="?", default=None, help="document ID of one document to judge")
    pjw.add_argument("--all", action="store_true", help="judge each not-judged document of the knowledge base (requires --kb)")
    pjw.add_argument("--list", action="store_true", help="show the not-judged documents of the knowledge base and make no provider call (requires --kb)")
    pjw.add_argument("--kb", default=None, help="personal knowledge base ('personal', 18-digit number, internal ID, or label)")
    pjw.add_argument("--json", action="store_true", help="output result in JSON format")
    pjw.set_defaults(func=cmd_judge_worldview)

    # Alias: summary-regenerate
    psum = sub.add_parser(
        "summary-regenerate",
        help="alias for 'regenerate --summary'",
        description="Selectively regenerate document summary using LLM (alias for 'regenerate --summary').",
    )
    psum.add_argument("target", nargs="?", default=None, help="document ID, share token, URL, or permalink (/silvercord/token)")
    psum.add_argument("-t", "--theme", default=None, help="target theme ID, sequence number, or label")
    psum.add_argument("--token", default=None, help="specific share token")
    psum.add_argument("--doc-id", default=None, help="specific document ID")
    psum.add_argument("--corrupted", action="store_true", help="scan all documents with corrupted AsciiDoc syntax")
    psum.add_argument("--missing", "--missing-summary", action="store_true", dest="missing_summary",
                      help="scan all documents with missing summary in database")
    psum.add_argument("--tables", "--has-tables", action="store_true", dest="tables",
                      help="automatically scan and target all documents containing tables")
    psum_refetch = psum.add_mutually_exclusive_group()
    psum_refetch.add_argument("--refetch", action="store_true",
                              help="re-fetch document content with raw_char_budget limit before regenerating")
    psum_refetch.add_argument("--refetch-full", action="store_true",
                              help="re-fetch full document content without character limit before regenerating")
    psum.add_argument("--apply", action="store_true", help="execute LLM regeneration and overwrite database (default: dry-run)")
    psum.add_argument("--force", "-f", action="store_true", help="force overwrite even if summary is already up-to-date")
    psum.add_argument("--dry-run", action="store_true", help="simulate inspection without modifying database (default)")
    psum.add_argument("--effort", default=None, help="LLM reasoning effort level (low, medium, high)")
    psum.add_argument("--json", action="store_true", help="output in JSON format")
    psum.set_defaults(func=cmd_summary_regenerate)

    pfs = sub.add_parser(
        "format-status",
        help="check document render format distribution and migration status",
        description="Inspect document render format distribution (Markdown vs AsciiDoc) and report migration progress.",
    )
    pfs.add_argument("--format", choices=["adoc"], default=None,
                     help="target render format (default: adoc)")
    pfs.add_argument("--json", action="store_true", help="output format distribution in JSON format")
    pfs.set_defaults(func=cmd_format_status)

    pfm = sub.add_parser(
        "format-migrate",
        help="inspect and selectively migrate document render formats (default: dry-run, requires --apply)",
        description="Inspect and selectively migrate document detail formats between Markdown and AsciiDoc.",
    )
    pfm.add_argument("--format", choices=["adoc"], default=None,
                     help="target render format (default: adoc)")
    pfm.add_argument("--apply", action="store_true", help="apply format migration (default: dry-run only)")
    pfm.add_argument("--dry-run", action="store_true", help="simulate format migration without database changes (default)")
    pfm.add_argument("--yes", "-y", action="store_true", help="confirm without interactive prompt")
    pfm.add_argument("--json", action="store_true", help="output migration summary in JSON format")
    pfm.set_defaults(func=cmd_format_migrate)

    prc = sub.add_parser(
        "recompile-html",
        help="recompile detail_html for all documents using latest AOT renderer (zero LLM calls)",
        description="Recompile detail_html for all documents using the latest AOT HTML renderer without making LLM calls.",
    )
    prc.add_argument("target", nargs="?", default=None, help="optional document target (ID, URL, share URL) to recompile specific document")
    prc.add_argument("-t", "--theme", default=None, help="target theme ID, sequence number, or label")
    prc.add_argument("--all", action="store_true", help="recompile all documents across all active themes")
    prc.set_defaults(func=cmd_recompile_html)

    pbi = sub.add_parser(
        "backfill-images",
        help="queue documents missing body images for background fetching",
        description="Queue documents missing cached body images into refresh_queue for slow background fetching.",
    )
    pbi.add_argument("--limit", type=int, default=0, help="maximum documents to queue (0 = all)")
    pbi.set_defaults(func=cmd_backfill_images)

    pw = sub.add_parser(
        "watch",
        help="manage periodic re-crawling watch settings for documents",
        description="Enable, disable, configure intervals, or list documents configured for periodic re-crawling.",
    )
    pw.add_argument("target", nargs="?", default=None, help="target document ID, URL, or share link (or omit with --list)")
    pw.add_argument("--doc-id", default=None, help="specific document ID")
    pw.add_argument("--on", action="store_true", help="enable periodic watch for document")
    pw.add_argument("--off", action="store_true", help="disable periodic watch for document")
    pw.add_argument("--interval-days", type=float, default=None, help="re-crawl interval in days")
    pw.add_argument("--list", action="store_true", help="list all documents currently watched")
    pw.set_defaults(func=cmd_watch)

    pdt = sub.add_parser(
        "doc-title",
        help="update document title and recompute minhash signature",
        description="Update document title and recompute its MinHash LSH signature in the database.",
    )
    pdt.add_argument("target", help="target document ID, URL, or share link")
    pdt.add_argument("title", help="new document title")
    pdt.add_argument("-t", "--theme", default=None, help="target theme ID, sequence number, or label")
    pdt.set_defaults(func=cmd_doc_title)

    pdoc = sub.add_parser(
        "doc",
        help="manage document status flags (pin, hide, seen)",
        description="Manage document status flags: pin/unpin to top, hide/unhide from public listings, or mark seen/unseen.",
    )
    pdoc.add_argument("target", help="target document ID, URL, or share link")
    pdoc_pin = pdoc.add_mutually_exclusive_group()
    pdoc_pin.add_argument("--pin", action="store_true", help="pin document to top of list")
    pdoc_pin.add_argument("--unpin", action="store_true", help="unpin document")
    pdoc_hide = pdoc.add_mutually_exclusive_group()
    pdoc_hide.add_argument("--hide", action="store_true", help="hide document from public/listing")
    pdoc_hide.add_argument("--unhide", action="store_true", help="unhide document")
    pdoc_seen = pdoc.add_mutually_exclusive_group()
    pdoc_seen.add_argument("--seen", action="store_true", help="mark document as seen/read")
    pdoc_seen.add_argument("--unseen", action="store_true", help="mark document as unseen/unread")
    pdoc.add_argument("-t", "--theme", default=None, help="target theme ID, sequence number, or label")
    pdoc.add_argument("--json", action="store_true", help="output result in JSON format")
    pdoc.set_defaults(func=cmd_doc)

    pshare = sub.add_parser(
        "share",
        help="generate and print external anonymous share link and token for a document",
        description="Create and display an anonymous, read-only external permalink (/silvercord/token) and 16-character token for a document.",
    )
    pshare.add_argument("target", help="target document ID, URL, or existing share link")
    pshare.add_argument("-t", "--theme", default=None, help="target theme ID, sequence number, or label")
    pshare.add_argument("--json", action="store_true", help="output share token and URL in JSON format")
    pshare.set_defaults(func=cmd_share)

    psrv = sub.add_parser(
        "server",
        help="check server readiness for network mode or federation",
        description="Run server readiness checks. The admin API uses the same checks before a mode or federation change.",
    )
    psrv_sub = psrv.add_subparsers(dest="server_action", required=True)
    psrv_check = psrv_sub.add_parser(
        "check",
        help="run readiness checks and exit with 0 only when all checks pass",
        description="Run the network-mode readiness checks (G1-G9) or the federation readiness checks (GF1-GF20). The exit code is 0 only when all required checks pass.",
    )
    psrv_kind = psrv_check.add_mutually_exclusive_group(required=True)
    psrv_kind.add_argument("--network", action="store_true", help="run the network-mode readiness checks G1-G9")
    psrv_kind.add_argument("--federation", action="store_true", help="run the federation readiness checks GF1-GF20")
    psrv_check.add_argument("--json", action="store_true", help="output the readiness report in JSON format")
    psrv_check.set_defaults(func=cmd_server)

    pfed = sub.add_parser(
        "federation",
        help="federation maintenance: recovery after the loss of the sidecar database, cleanup of the media cache",
        description="Federation maintenance commands for the admin.",
    )
    pfed_sub = pfed.add_subparsers(dest="federation_action", required=True)
    pfed_requeue = pfed_sub.add_parser(
        "requeue",
        help="set outbox tasks that the sidecar took to pending again, after the loss of the sidecar database",
        description="Use this command after the sidecar database (data/fedify/fedify.db) was lost. The deliveries in its queue are lost. This command sets the tasks with the status handed_off to pending again, so the sidecar sends them again with the same activity IDs. Without --apply the command only counts the tasks.",
    )
    pfed_requeue.add_argument("--max-age-hours", type=float, default=72.0, help="only tasks that were handed off in this number of hours (default: 72, the retry period of a delivery)")
    pfed_requeue.add_argument("--apply", action="store_true", help="change the tasks. Without this option the command only counts them")
    pfed_requeue.add_argument("--json", action="store_true", help="output the result in JSON format")
    pfed_requeue.set_defaults(func=cmd_federation)
    pfed_prune = pfed_sub.add_parser(
        "prune",
        help="delete the media cache entries of the federation client that are old or have no item",
        description="Delete the media cache entries without an access in the number of days of the admin setting media_evict_days, and the entries that no timeline item uses, with their files in the media store. The api process does the same one time each day. Without --apply the command only counts the entries.",
    )
    pfed_prune.add_argument("--apply", action="store_true", help="delete the entries. Without this option the command only counts them")
    pfed_prune.add_argument("--json", action="store_true", help="output the result in JSON format")
    pfed_prune.set_defaults(func=cmd_federation)

    pmedia = sub.add_parser(
        "media",
        help="media storage: migrate the local media into the object storage",
        description="Media storage commands for the admin.",
    )
    pmedia_sub = pmedia.add_subparsers(dest="media_action", required=True)
    pmedia_migrate = pmedia_sub.add_parser(
        "migrate",
        help="copy the local media into the object storage (default: dry-run, requires --apply)",
        description="Copy the files of data/media and data/images into the bucket of the object storage settings. Each file is uploaded, read back, and compared by SHA-256. A file that is in the bucket with the same hash is skipped, so the command can run again. Without --apply the command only counts the files.",
    )
    pmedia_migrate.add_argument("--to", choices=["object-storage"], required=True, help="the target of the migration")
    pmedia_migrate.add_argument("--apply", action="store_true", help="copy the files. Without this option the command only counts them")
    pmedia_migrate.add_argument("--dry-run", action="store_true", help="count the files without a change (default)")
    pmedia_migrate.add_argument("--delete-source", action="store_true", help="delete the local files after all files passed (needs --apply and a media host)")
    pmedia_migrate.add_argument("--json", action="store_true", help="output the result in JSON format")
    pmedia_migrate.set_defaults(func=cmd_media)

    pfeeds = sub.add_parser(
        "feeds",
        help="account feeds: poll RSS, Atom, and JSON Feed subscriptions now",
        description="Account feed commands. The api process also polls the due feeds on a schedule.",
    )
    pfeeds_sub = pfeeds.add_subparsers(dest="feeds_action", required=True)
    pfeeds_poll = pfeeds_sub.add_parser(
        "poll",
        help="poll the due feeds now (or all selected feeds with --force)",
        description="Poll account feeds with conditional GET. Without --force only the feeds that are due are polled, as the scheduler does. A failure (429, 5xx, a network error, or a body that is not a feed) sets a backoff.",
    )
    pfeeds_poll.add_argument("--account", type=int, default=None, help="only the feeds of this account ID")
    pfeeds_poll.add_argument("--feed", type=int, default=None, help="only this feed ID")
    pfeeds_poll.add_argument("--force", action="store_true", help="also poll feeds that are not due or are in backoff")
    pfeeds_poll.add_argument("--limit", type=int, default=100, help="maximum number of feeds (default: 100)")
    pfeeds_poll.add_argument("--json", action="store_true", help="output the result in JSON format")
    pfeeds_poll.set_defaults(func=cmd_feeds)

    pdm = sub.add_parser(
        "doc-merge",
        help="inspect document merge candidates, proposals, merges, and run sweeps",
        description="Document merge read and sweep commands: list candidates, run sweeps (--dry-run supported), list proposals, and list merges. Verdicts and splits are person-only via the WebUI.",
    )
    pdm_sub = pdm.add_subparsers(dest="dm_action", required=True)
    pdm_cand = pdm_sub.add_parser("candidates", help="list document merge candidates", description="List document merge candidates for one knowledge base or all knowledge bases.")
    pdm_cand.add_argument("-t", "--theme", default=None, help="target theme ID, sequence number, or label (default: all knowledge bases)")
    pdm_cand.add_argument("--status", default="open", choices=["open", "judged", "closed", "all"], help="filter candidates by status (default: open)")
    pdm_cand.add_argument("--detect", action="store_true", help="run deterministic candidate detection before listing")
    pdm_cand.add_argument("--limit", type=int, default=50, help="maximum candidates to show (0 = all, default: 50)")
    pdm_cand.add_argument("--yes", "-y", action="store_true", help="non-interactive confirmation flag")
    pdm_cand.add_argument("--json", action="store_true", help="output AgentOutput JSON summary")
    pdm_sweep = pdm_sub.add_parser("sweep", help="run or simulate a document merge sweep", description="Evaluate open document merge candidates with the server LLM provider (or simulate with --dry-run).")
    pdm_sweep_scope = pdm_sweep.add_mutually_exclusive_group()
    pdm_sweep_scope.add_argument("-t", "--theme", default=None, help="target theme ID, sequence number, or label")
    pdm_sweep_scope.add_argument("--all", action="store_true", help="sweep all knowledge bases")
    pdm_sweep.add_argument("--dry-run", action="store_true", help="count open candidates and estimated model calls without calling the provider")
    pdm_sweep.add_argument("--limit", type=int, default=None, help="maximum model calls in this sweep")
    pdm_sweep.add_argument("--yes", "-y", action="store_true", help="non-interactive confirmation flag")
    pdm_sweep.add_argument("--json", action="store_true", help="output AgentOutput JSON summary")
    pdm_prop = pdm_sub.add_parser("proposals", help="list document merge proposals", description="List document merge and split proposals.")
    pdm_prop.add_argument("-t", "--theme", default=None, help="target theme ID, sequence number, or label (default: all knowledge bases)")
    pdm_prop.add_argument("--status", default=None, choices=["open", "applied", "rejected", "invalid", "expired"], help="filter proposals by status")
    pdm_prop.add_argument("--kind", default=None, choices=["duplicate", "compilation", "split"], help="filter proposals by kind")
    pdm_prop.add_argument("--limit", type=int, default=50, help="maximum proposals to show (0 = all, default: 50)")
    pdm_prop.add_argument("--yes", "-y", action="store_true", help="non-interactive confirmation flag")
    pdm_prop.add_argument("--json", action="store_true", help="output AgentOutput JSON summary")
    pdm_merges = pdm_sub.add_parser("merges", help="list document merges", description="List open or split document merges.")
    pdm_merges.add_argument("-t", "--theme", default=None, help="target theme ID, sequence number, or label (default: all knowledge bases)")
    pdm_merges.add_argument("--state", default=None, choices=["open", "split"], help="filter merges by state")
    pdm_merges.add_argument("--limit", type=int, default=50, help="maximum merges to show (0 = all, default: 50)")
    pdm_merges.add_argument("--yes", "-y", action="store_true", help="non-interactive confirmation flag")
    pdm_merges.add_argument("--json", action="store_true", help="output AgentOutput JSON summary")
    pdm.set_defaults(func=cmd_doc_merge)

    prc2 = sub.add_parser(
        "recanonicalize",
        help="recompute canonical_url for documents with current rules (default: dry-run, requires --apply)",
        description="Recalculate canonical_url for existing documents using current normalization and tracking removal rules.",
    )
    prc2.add_argument("--apply", action="store_true", help="apply recalculated canonical URLs to database (default: dry-run only)")
    prc2.add_argument("--dry-run", action="store_true", help="simulate URL recalculation without modifying database (default)")
    prc2.add_argument("-t", "--theme", default=None, help="target theme ID, sequence number, or label")
    prc2.set_defaults(func=cmd_recanonicalize)

    ppg = sub.add_parser(
        "purge",
        help="atomically purge legacy/corrupted documents with tombstones, disk unlink, broken reference cleanup & vacuum (default: dry-run, requires --apply)",
        description="Atomically purge documents from database tables, unlink disk files, clean up broken references, and record tombstones.",
    )
    ppg.add_argument("target", nargs="?", default=None, help="target document ID, URL, permalink (/silvercord/token), or search keyword to purge")
    ppg.add_argument("-t", "--theme", default=None, help="target theme ID, sequence number, or label")
    ppg.add_argument("--doc-id", default=None, help="specific document ID to purge")
    ppg.add_argument("--token", default=None, help="specific share token to identify document")
    ppg.add_argument("--url", default=None, help="specific URL to purge")
    ppg.add_argument("--canonical-url", default=None, help="specific canonical URL to purge")
    ppg.add_argument("--pattern", default=None, help="search pattern across document id, url, title, and raw text")
    ppg.add_argument("--reason", default="manual_purge", help="reason recorded in tombstone registry (default: manual_purge)")
    ppg.add_argument(
        "--no-tombstone",
        action="store_true",
        help="skip registering document fingerprints into purged_tombstones (allows future re-ingestion)",
    )
    ppg.add_argument(
        "--untombstone",
        action="store_true",
        help="lift and delete tombstone registry for target document or URL to allow re-ingestion",
    )
    ppg.add_argument("--apply", action="store_true", help="execute actual purge, tombstone creation, and disk compaction (default: dry-run only)")
    ppg.add_argument("--dry-run", action="store_true", help="simulate purge inspection without modifying database (default)")
    ppg.add_argument("--yes", "-y", action="store_true", help="confirm purge operation without interactive prompt")
    ppg.add_argument("--json", action="store_true", help="output purge report in JSON format")
    ppg.set_defaults(func=cmd_purge)

    put = sub.add_parser(
        "untombstone",
        help="lift and delete tombstone from registry to allow document re-ingestion",
        description="Lift and delete tombstone from registry, unblocking document re-ingestion.",
    )
    put.add_argument("target", nargs="?", default=None, help="target document ID, URL, or keyword to lift tombstone")
    put.add_argument("-t", "--theme", default=None, help="target theme ID, sequence number, or label")
    put.add_argument("--doc-id", default=None, help="specific document ID")
    put.add_argument("--url", default=None, help="specific URL")
    put.add_argument("--canonical-url", default=None, help="specific canonical URL")
    put.add_argument("--pattern", default=None, help="pattern to match in tombstone registry")
    put.add_argument("--json", action="store_true", help="output result in JSON format")
    put.set_defaults(func=cmd_untombstone)

    pau = sub.add_parser(
        "audit",
        help="comprehensive system audit: inspect knowledge graph integrity, residuals, and tombstones (broken reference cleanup with --heal)",
        description="Comprehensive audit of knowledge graph integrity, residual database records, disk files, and tombstones.",
    )
    pau.add_argument("target", nargs="?", default=None, help="search keyword, URL, share token, or ID to audit")
    pau.add_argument("--pattern", default=None, help="search pattern across database tables and disk files")
    pau.add_argument(
        "--check",
        choices=["all", "graph", "residuals", "integrity", "tombstone"],
        default="all",
        help="scope of audit: all (full system), graph (knowledge graph integrity), residuals (tombstones and disk storage), integrity, tombstone (default: all)",
    )
    pau.add_argument("--heal", "--apply", action="store_true", dest="heal", help="clean up the broken references that the audit found (orphan relations, ghost entities, FTS desync)")
    pau.add_argument("-t", "--theme", default=None, help="target theme ID, sequence number, or label")
    pau.add_argument("--json", action="store_true", help="output audit report in JSON format")
    pau.set_defaults(func=cmd_audit)

    pam = sub.add_parser(
        "artifact-migrate",
        help="migrate legacy gzip (.txt.gz) artifacts to zstandard (.txt.zst) (default: dry-run, requires --apply)",
        description="Migrate legacy gzip-compressed raw artifacts (.txt.gz) to zstandard (.txt.zst) across data directories.",
    )
    pam.add_argument("--apply", action="store_true", help="apply actual migration from gzip to zstandard (default: dry-run)")
    pam.add_argument("--dry-run", action="store_true", help="simulate artifact migration without modifying disk files (default)")
    pam.add_argument("--level", type=int, default=3, help="zstandard compression level from 1 to 22 (default: 3)")
    pam.add_argument("--stop-on-error", action="store_true", help="stop migration immediately if an error occurs during migration")
    pam.add_argument("--json", action="store_true", help="output migration summary in JSON format")
    pam.set_defaults(func=cmd_artifact_migrate)

    pq = sub.add_parser(
        "queue",
        help="inspect asynchronous processing queues (inbox, refresh, expand)",
        description="Inspect status, distributions, and pending/error items across raw_inbox, refresh_queue, and expand_queue.",
    )
    pq.add_argument("action", nargs="?", default="status", choices=["status", "list"], help="queue action: status or list (default: status)")
    pq.add_argument("queue_name", nargs="?", choices=["inbox", "refresh", "expand"],
                    help="specific queue to inspect: inbox, refresh, or expand")
    pq.add_argument("--name", choices=["inbox", "refresh", "expand"], default=None,
                    help="deprecated alias for the positional queue name")
    pq.add_argument("--limit", type=int, default=20, help="limit items shown (default: 20)")
    pq.add_argument("--json", action="store_true", help="output queue metrics in JSON format")
    pq.set_defaults(func=cmd_queue)

    pts = sub.add_parser(
        "truncation-status",
        aliases=["truncation-scan"],
        help="inspect raw text truncation status and missing metadata across documents",
        description="Inspect documents for legacy character slicing and missing raw_truncated metadata.",
    )
    pts.add_argument("target", nargs="?", default=None, help="target document ID, URL, or share link")
    pts.add_argument("--doc-id", default=None, help="specific document ID")
    pts.add_argument("--json", action="store_true", help="output truncation diagnosis in JSON format")
    pts.set_defaults(func=cmd_truncation_status)

    ptb = sub.add_parser(
        "truncation-backfill",
        aliases=["backfill-truncation"],
        help="backfill raw_truncated metadata for historical sliced documents (default: dry-run, requires --apply)",
        description="Backfill raw_truncated metadata flags for historical sliced documents into documents.meta.",
    )
    ptb.add_argument("target", nargs="?", default=None, help="target document ID, URL, or share link")
    ptb.add_argument("--doc-id", default=None, help="specific document ID")
    ptb.add_argument("--apply", action="store_true", help="apply metadata backfill to documents.meta (default: dry-run only)")
    ptb.add_argument("--dry-run", action="store_true", help="simulate backfill without modifying database (default)")
    ptb.add_argument("--force", action="store_true", help="force re-evaluation for all documents even if already marked")
    ptb.add_argument("--mark-refresh", action="store_true", help="queue detected truncated documents into refresh_queue for re-fetching full text")
    ptb.add_argument("--yes", "-y", action="store_true", help="confirm backfill without interactive prompt")
    ptb.add_argument("--json", action="store_true", help="output backfill summary in JSON format")
    ptb.set_defaults(func=cmd_truncation_backfill)

    pscan = sub.add_parser(
        "stt-scan",
        aliases=["scan-stt"],
        help="scan and diagnose STT documents, truncation status, and detail writing state",
        description="Scan audio/video documents to diagnose speech-to-text (STT) status, transcript length, and detail generation.",
    )
    pscan.add_argument("target", nargs="?", default=None, help="target document ID, URL, or share link")
    pscan.add_argument("--doc-id", default=None, help="specific document ID")
    pscan.add_argument("--json", action="store_true", help="output STT diagnosis in JSON format")
    pscan.set_defaults(func=cmd_stt_scan)

    pstt = sub.add_parser(
        "stt-backfill",
        aliases=["backfill-stt"],
        help="backfill is_stt metadata and STT tag for historical audio/video documents (default: dry-run, requires --apply)",
        description="Backfill is_stt metadata and 'stt' tag for historical audio/video documents missing STT markers.",
    )
    pstt.add_argument("target", nargs="?", default=None, help="target document ID, URL, or share link")
    pstt.add_argument("--doc-id", default=None, help="specific document ID")
    pstt.add_argument("--apply", action="store_true", help="apply STT metadata backfill to documents.meta (default: dry-run only)")
    pstt.add_argument("--dry-run", action="store_true", help="simulate STT backfill without modifying database (default)")
    pstt.add_argument("--force", action="store_true", help="force re-evaluation for all STT documents even if already marked")
    pstt.add_argument("--json", action="store_true", help="output backfill summary in JSON format")
    pstt.set_defaults(func=cmd_stt_backfill)

    pvr = sub.add_parser(
        "video-reprocess",
        aliases=["reprocess-video"],
        help="re-fetch publisher CC captions or fall back to STT, then refresh video document",
        description="Re-fetch publisher closed captions (CC) or fall back to STT audio transcription, then refresh the video document.",
    )
    pvr.add_argument("target", nargs="?", default=None, help="target video document ID, video URL, or share link")
    pvr.add_argument("--doc-id", default=None, help="specific document ID (e.g. doc_b19da8da2980)")
    pvr.add_argument("--apply", action="store_true", help="execute actual video reprocessing and database update (default: dry-run)")
    pvr.add_argument("--force", "-f", action="store_true", help="force overwrite even if transcript already exists")
    pvr.add_argument("--effort", default=None, help="LLM reasoning effort level (low, medium, high)")
    pvr.add_argument("--format", choices=["adoc"], default=None, help="detail render format (adoc only, RD23)")
    pvr.add_argument("--json", action="store_true", help="output result in JSON format")
    pvr.set_defaults(func=cmd_video_reprocess)

    preembed = sub.add_parser(
        "re-embed",
        aliases=["reembed"],
        help="re-compute embeddings or run shadow backfill, calibration, and cutover",
        description="Re-compute vector embeddings or orchestrate non-blocking shadow backfill (--target-space, --mode sync|batch), 4-tier threshold calibration (--calibrate), and atomic cutover (--cutover).",
    )
    preembed.add_argument("--limit", type=int, default=0, help="limit number of entities to re-embed (0 = all)")
    preembed.add_argument("--dry-run", action="store_true", help="simulate re-embedding without writing to database")
    preembed.add_argument("--target-space", default=None, help="shadow target space_id (e.g. google:gemini-embedding-2:3072:v2_prompt) or model name")
    preembed.add_argument("--mode", choices=["sync", "batch"], default="sync", help="shadow backfill mode: sync or Gemini Batch API (50%% discount)")
    preembed.add_argument("--calibrate", action="store_true", help="run 4-tier resolution threshold shadow calibration report")
    preembed.add_argument("--cutover", action="store_true", help="atomically cut over active_space_id to target_space_id")
    preembed.add_argument("--no-cutover", action="store_true", help="keep shadow vectors in target_space_id without cutover")
    preembed.set_defaults(func=cmd_reembed)

    plink = sub.add_parser(
        "link-relations",
        help="discover and link cross-document relationships across knowledge base via vector similarity",
        description="Discover and link cross-document relationships across knowledge base entities using vector similarity and LLM judge.",
    )
    plink.add_argument("--limit", type=int, default=50, help="limit number of candidate entity pairs to evaluate (default: 50)")
    plink.add_argument("--min-score", type=float, default=None, help="minimum cosine similarity threshold (default: config CLAIRE_SIM_TIER_RELATIONAL 0.70)")
    plink.add_argument("--dry-run", action="store_true", help="simulate relation judging without writing to database")
    plink.set_defaults(func=cmd_link_relations)

    pent = sub.add_parser(
        "entity",
        help="manage knowledge graph entity primary representative labels and aliases",
        description="Manage primary representative labels and aliases for knowledge graph entities.",
    )
    pent_sub = pent.add_subparsers(dest="entity_cmd", required=True)

    pes = pent_sub.add_parser(
        "select-label",
        aliases=["promote"],
        help="select one of the entity's existing aliases as its primary representative label",
        description="Promote an existing entity alias to its primary representative label, updating the database.",
    )
    pes.add_argument("target", help="target entity ID, exact name, or alias")
    pes.add_argument("--to", "--label", "-l", required=True, dest="to", help="existing alias to promote to primary representative label")
    pes.add_argument("--apply", action="store_true", help="apply label swap to database (default: dry-run)")
    pes.add_argument("--dry-run", action="store_true", help="simulate label swap without modifying database (default)")
    pes.add_argument("-t", "--theme", default=None, help="target theme ID, sequence number, or label")
    pes.add_argument("--json", action="store_true", help="output result in JSON format")
    pes.set_defaults(func=cmd_entity_select_label)

    peb = pent_sub.add_parser(
        "batch-labels",
        aliases=["batch"],
        help="batch select primary representative labels from aliases using a JSON rules file",
        description="Batch promote entity aliases to primary representative labels using a JSON mapping rules file.",
    )
    peb.add_argument("--rules", "-r", required=True, help="path to JSON rules file with {target: chosen_alias} mappings")
    peb.add_argument("--apply", action="store_true", help="apply batch label swaps to database (default: dry-run)")
    peb.add_argument("--dry-run", action="store_true", help="simulate batch label swaps without modifying database (default)")
    peb.add_argument("-t", "--theme", default=None, help="target theme ID, sequence number, or label")
    peb.add_argument("--json", action="store_true", help="output result in JSON format")
    peb.set_defaults(func=cmd_entity_batch_labels)

    pexp = sub.add_parser(
        "export-graph",
        help="export knowledge graph topology snapshot to compressed bundle (.tar.zst)",
        description="Export entities, relations, and sanitized document metadata to a zstd-compressed bundle without vector embeddings or secret credentials.",
    )
    pexp.add_argument(
        "-t",
        "--theme",
        default=0,
        help="target theme ID or sequence number (default: 0)",
    )
    pexp.add_argument(
        "-o",
        "--output",
        default=None,
        help="output file path for exported bundle archive (optional)",
    )
    pexp.add_argument(
        "--json",
        action="store_true",
        help="output bundle metadata in JSON format",
    )
    pexp.set_defaults(func=cmd_export_graph)

    pimp = sub.add_parser(
        "import-graph",
        help="import knowledge graph topology snapshot from bundle (.tar.zst)",
        description="Import entities, relations, and document metadata from a graph bundle into a target theme database.",
    )
    pimp.add_argument(
        "bundle_path",
        help="path to graph bundle archive file (.tar.zst)",
    )
    pimp.add_argument(
        "-t",
        "--theme",
        default=None,
        help="target theme ID, public KB number, or label (optional)",
    )
    pimp.add_argument(
        "--target-db",
        default=None,
        help="explicit target SQLite database file path (overrides theme db path)",
    )
    pimp.add_argument(
        "--json",
        action="store_true",
        help="output import results in JSON format",
    )
    pimp.set_defaults(func=cmd_import_graph)

    psl = sub.add_parser(
        "setup-link",
        help="make the one-time setup link of the first administrator",
        description="Make a link that opens /setup one time. The link is valid for one hour, a new link stops the link before it, and no link is made after the administrator setup is complete. The token of the link has 256 random bits; the server keeps only its SHA-256 digest.",
    )
    psl.add_argument("--json", action="store_true", help="output the link in JSON format")
    psl.set_defaults(func=cmd_setup_link)

    prp = sub.add_parser(
        "reset-password",
        help="reset an account local password and revoke active sessions",
        description="Set a new local scrypt password for an account, optionally generate a 24-character password, revoke active sessions and OAuth tokens unless --keep-sessions is passed, and write an admin_audit record.",
    )
    prp.add_argument("--username", required=True, help="target account username")
    prp_mode = prp.add_mutually_exclusive_group()
    prp_mode.add_argument("--generate", action="store_true", help="generate a 24-character policy-compliant random password")
    prp_mode.add_argument("--password-stdin", action="store_true", help="read the new password from standard input")
    prp.add_argument("--keep-sessions", action="store_true", help="do not revoke active auth_sessions or oauth_tokens")
    prp.add_argument("--json", action="store_true", help="output reset summary in JSON format")
    prp.set_defaults(func=cmd_reset_password)

    pidp = sub.add_parser(
        "idp-migrate-issuer",
        help="list orphaned IdP issuers or migrate linked identities to a configured OIDC entry (default: dry-run)",
        description="List orphaned IdP issuer URLs in auth.db or migrate linked account identities from an old issuer URL to a configured OIDC entry when the IdP keeps the same user sub values (default: dry-run; pass --apply to execute).",
    )
    pidp.add_argument("--list-orphans", action="store_true", help="list orphaned issuers in auth.db and configured OIDC entries (read-only)")
    pidp.add_argument("--from-issuer", default=None, help="old issuer URL whose linked identities should be migrated")
    pidp.add_argument("--to-entry", default=None, help="target configured OIDC IdP entry ID in idp_providers.json")
    pidp.add_argument("--apply", action="store_true", help="execute the migration, end old IdP browser sessions, and write an admin_audit record (default: dry-run)")
    pidp.add_argument("--dry-run", action="store_true", help="simulate the migration without modifying auth.db or claire.db (default)")
    pidp.add_argument("--json", action="store_true", help="output result in JSON format")
    pidp.set_defaults(func=cmd_idp_migrate_issuer)

    ptbox = sub.add_parser(
        "tbox-reconcile",
        help="run deterministic TBox symmetry, bounded transitivity, and contradiction reconciliation (default: dry-run)",
        description="Run deterministic zero-LLM TBox symmetry completion, bounded transitivity closure, and contradiction tagging (default: dry-run; pass --apply to materialize).",
    )
    ptbox.add_argument("--kb", default=None, help="target KB ('personal', external KB number, internal ID, or exact label; omit to scan all KBs)")
    ptbox.add_argument("--apply", action="store_true", help="materialize inferences and contradiction tags (default: dry-run)")
    ptbox.add_argument("--dry-run", action="store_true", help="simulate reconciliation without modifying database (default)")
    ptbox.add_argument("--max-hops", type=int, default=2, help="maximum hop bound for RULE_TRANSITIVE (default: 2, max: 3)")
    ptbox.add_argument("--migrate-legacy", action="store_true", help="deterministically migrate legacy part_of (Person -> Org) propositions to member_of")
    ptbox.add_argument("--yes", "-y", action="store_true", help="non-interactive confirmation flag (does not apply without --apply)")
    ptbox.add_argument("--json", action="store_true", help="output AgentOutput JSON summary")
    ptbox.set_defaults(func=cmd_tbox_reconcile)

    return p


def main(argv: list[str] | None = None) -> int:
    from .api.agent import with_agent_contract

    parser = build_parser()
    args, unknown = parser.parse_known_args(argv)
    
    # 만약 전역으로 --json 플래그가 넘어왔다면(어느 서브커맨드든), args.json을 강제로 세팅
    if "--json" in (argv or sys.argv):
        setattr(args, "json", True)

    if "--json" in unknown:
        unknown = [u for u in unknown if u != "--json"]

    if unknown:
        parser.error(f"unrecognized arguments: {' '.join(unknown)}")

    if not hasattr(args, "func"):
        parser.print_help()
        return 2

    # Agent Contract 래퍼 적용
    wrapped_func = with_agent_contract(args.func)

    try:
        return wrapped_func(args)
    except KeyboardInterrupt:
        print("\n[!] The user stopped the operation.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
