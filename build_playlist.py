#!/usr/bin/env python3
"""
M3U Playlist Cleaner & Organizer
پاکژکردنەوە و ڕێکخستنی خۆکاری پلەیلیستی M3U

Features:
- Blocklist filtering (skip channels containing blocked keywords)
- Automatic categorization via configurable keyword rules (categories.json)
- Duplicate stream removal (by URL)
- Channel name cleanup (removes quality tags like 1080p, HD, etc.)
- Correctly handles extra M3U tags between #EXTINF and the stream URL
  (#EXTVLCOPT, #KODIPROP, #EXTGRP, #EXTHTTP, etc.) instead of assuming
  the URL is always the very next line
- Sorts channels by category priority, optionally alphabetically within category
- Writes to a NEW output file by default (never silently overwrites your source)
- Detailed run report (counts + per-category breakdown) saved next to the output
- Unmatched channels are relabeled to a single bilingual "Uncategorized" group
  instead of being left with whatever raw group-title they arrived with
"""

from __future__ import annotations

import os
import re
import json
import logging
import argparse
from datetime import datetime
from urllib.parse import urlsplit

# ==========================================
# Defaults (all overridable via CLI flags)
# ==========================================
DEFAULT_INPUT = "playlist.m3u"
DEFAULT_OUTPUT = "playlist_clean.m3u"
DEFAULT_BLOCKLIST_FILE = "blocklist.txt"
DEFAULT_CATEGORIES_FILE = "categories.json"
DEFAULT_FALLBACK_FILE = "categories-fallback.json"  # second pass: only for channels categories.json could not place
DEFAULT_LAYOUT_FILE = "category-layout.json"  # display order of groups + sub-order inside a group
DEFAULT_LOGOS_FILE = "category-logos.json"   # {"Category": "logo url"} used for live channels with no logo

# Internal priority key for anything that matches no category keyword.
# Always sorts last. The label actually written into group-title is
# UNCATEGORIZED_LABEL below, not this raw key.
UNCATEGORIZED_KEY = "Other"
REGROUP_KEY = "General"   # catch-all group whose channels also go through the fallback rules
UNCATEGORIZED_LABEL = "Uncategorized"

DEFAULT_CATEGORIES = {
    "Kurdish Channels": ["kurd", "rudaw", "nrt", "ava", "kurdistan", "k24", "gkurd", "zagros"],
    "Sky Channels": ["sky cinema", "sky history", "sky arts", "sky nature", "sky kids", "sky one", "sky two", "sky sports"],
    "Sports": ["bein", "ssc", "sport", "channellive", "bt sport", "espn"],
}

QUALITY_TAG_RE = re.compile(
    # Quality words (HD, FHD, 4K, ...) are part of the names the owner chose: they are KEPT.
    r'\[.*?\]|\(.*?\)',
    re.IGNORECASE,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)-7s | %(message)s", datefmt="%H:%M:%S")
log = logging.getLogger("m3u_cleaner")


def same_stream_key(url):
    """The part of a stream URL that says which stream it is: host (any case,
    default port dropped), path without a trailing slash, and the query."""
    try:
        u = urlsplit(url.strip())
        host = (u.hostname or "").lower()
        port = u.port
    except ValueError:
        return url.strip()
    if port in (80, 443):
        port = None
    path = u.path.rstrip("/") or "/"
    return host + (":" + str(port) if port else "") + path + ("?" + u.query if u.query else "")


def load_blocklist(filepath: str) -> list[str]:
    """Load blocked keywords, one per line. Lines starting with '#' are comments."""
    if not os.path.exists(filepath):
        log.warning(f"Blocklist file not found, continuing without one: {filepath}")
        return []
    with open(filepath, "r", encoding="utf-8-sig") as f:
        return [line.strip().lower() for line in f if line.strip() and not line.startswith("#")]


def load_categories(filepath: str) -> dict:
    """Load category -> keyword rules from JSON if present, else use built-in defaults."""
    if os.path.exists(filepath):
        try:
            with open(filepath, "r", encoding="utf-8-sig") as f:
                data = json.load(f)
            log.info(f"Loaded {len(data)} categories from {filepath}")
            return data
        except (json.JSONDecodeError, OSError) as e:
            log.warning(f"Could not read {filepath} ({e}); using built-in defaults")
    return DEFAULT_CATEGORIES


def load_fallback(filepath: str) -> dict:
    if not os.path.exists(filepath):
        return {}
    try:
        with open(filepath, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError) as e:
        log.warning(f"Could not read {filepath} ({e}); no fallback rules")
        return {}


def load_layout(filepath: str) -> dict:
    """{"order": {"GROUP": {"after": "OTHER GROUP"}}, "sort": {"GROUP": [regex, ...]}, "pin": {"GROUP": [regex, ...]}}"""
    if not os.path.exists(filepath):
        return {}
    try:
        with open(filepath, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError) as e:
        log.warning(f"Could not read {filepath} ({e}); using categories.json order")
        return {}


def load_category_logos(filepath: str) -> dict:
    if not os.path.exists(filepath):
        return {}
    try:
        with open(filepath, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError) as e:
        log.warning(f"Could not read {filepath} ({e}); no default logos")
        return {}


def apply_default_logo(extinf_line: str, logo_url: str) -> str:
    """Fill in tvg-logo only when the channel has none (missing or empty)."""
    m = re.search(r'tvg-logo="([^"]*)"', extinf_line)
    if m:
        if m.group(1).strip():
            return extinf_line
        return extinf_line.replace(m.group(0), f'tvg-logo="{logo_url}"', 1)
    if ',' not in extinf_line:
        return extinf_line
    prefix, name = extinf_line.split(',', 1)
    return f'{prefix} tvg-logo="{logo_url}",{name}'


def categorize_channel(extinf_line: str, categories: dict, url: str = "") -> str:
    """First category (in categories.json order) with a matching keyword wins.

    Keyword forms:  "text"   plain substring of the whole #EXTINF line (lowercase)
                    "re:..." regex on the whole #EXTINF line
                    "n:..."  regex on the channel name only
                    "id:..." regex on the tvg-id (e.g. country suffix ".us@SD")
                    "u:..."  regex on the stream URL
    """
    extinf_lower = extinf_line.lower()
    name_lower = extinf_line.split(",", 1)[-1].strip().lower()
    m = re.search(r'tvg-id="([^"]*)"', extinf_line)
    id_lower = m.group(1).lower() if m else ""
    url_lower = url.strip().lower()
    for category, keywords in categories.items():
        for kw in keywords:
            if kw.startswith("re:"):
                hit = re.search(kw[3:], extinf_lower)
            elif kw.startswith("n:"):
                hit = re.search(kw[2:], name_lower)
            elif kw.startswith("id:"):
                hit = re.search(kw[3:], id_lower)
            elif kw.startswith("u:"):
                hit = re.search(kw[2:], url_lower)
            else:
                hit = kw in extinf_lower
            if hit:
                return category
    return UNCATEGORIZED_KEY


VOD_TYPE_RE = re.compile(r'tvg-type="(movie|series)"', re.IGNORECASE)
VOD_RANK = {"movie": 0, "series": 1}


def vod_type(extinf_line: str):
    """Return 'movie' / 'series' for VOD entries (tvg-type tag), else None (= live channel)."""
    m = VOD_TYPE_RE.search(extinf_line)
    return m.group(1).lower() if m else None


def get_group_title(extinf_line: str) -> str:
    m = re.search(r'group-title="([^"]*)"', extinf_line)
    return m.group(1) if m else UNCATEGORIZED_LABEL


def clean_name(extinf_line: str) -> str:
    """Strip bracketed junk ([..], (..)) from the display name only. Quality words like HD stay."""
    if ',' not in extinf_line:
        return extinf_line
    meta, name = extinf_line.split(',', 1)
    cleaned = QUALITY_TAG_RE.sub('', name)
    cleaned = ' '.join(cleaned.split())
    if not cleaned:
        cleaned = name.strip()
    return f"{meta},{cleaned}\n"


def set_group_title(extinf_line: str, category: str) -> str:
    """Set/replace the group-title attribute without corrupting the duration field.

    (The original script's version did `line.replace("#EXTINF:", "#EXTINF:-1 group-title=...")`,
    which -- when a channel had NO existing group-title -- left the original duration value
    stuck right after the new one, e.g. `#EXTINF:-1 group-title="X"-1,Channel Name`. Splitting
    on the first comma and rebuilding avoids that.)
    """
    if ',' not in extinf_line:
        return extinf_line
    prefix, name = extinf_line.split(',', 1)
    if 'group-title="' in prefix:
        prefix = re.sub(r'group-title="[^"]*"', f'group-title="{category}"', prefix)
    else:
        prefix = f'{prefix} group-title="{category}"'
    return f'{prefix},{name}'


def parse_playlist(lines: list[str]):
    """
    Walk raw M3U lines and yield (extinf_line, extra_tag_lines, url_line).
    Correctly skips over #EXTVLCOPT / #KODIPROP / #EXTGRP / etc. lines some
    providers place between #EXTINF and the actual stream URL, and safely
    skips a malformed #EXTINF that has no URL instead of misreading the
    next channel's line as its URL.
    """
    i, n = 0, len(lines)
    while i < n:
        if lines[i].startswith("#EXTINF:"):
            extinf_line = lines[i]
            j = i + 1
            extras = []
            while j < n and lines[j].startswith("#") and not lines[j].startswith("#EXTINF:"):
                extras.append(lines[j])
                j += 1
            if j < n and lines[j].strip() and not lines[j].startswith("#"):
                yield extinf_line, extras, lines[j]
                i = j + 1
            else:
                log.warning(f"Line {i + 1}: #EXTINF with no following URL, skipped")
                i = j
        else:
            i += 1


def process_playlist(input_file: str, output_file: str, blocklist_file: str, categories_file: str, sort_alpha: bool,
                     remove: bool = False):
    blocklist = load_blocklist(blocklist_file)
    categories = load_categories(categories_file)
    fallback = load_fallback(os.path.join(os.path.dirname(os.path.abspath(categories_file)), DEFAULT_FALLBACK_FILE))
    layout = load_layout(os.path.join(os.path.dirname(os.path.abspath(categories_file)), DEFAULT_LAYOUT_FILE))
    category_logos = load_category_logos(os.path.join(os.path.dirname(os.path.abspath(categories_file)), DEFAULT_LOGOS_FILE))
    log.info(f"Blocked keywords loaded: {len(blocklist)}")

    if not os.path.exists(input_file):
        log.error(f"Input playlist not found: {input_file}")
        return

    with open(input_file, "r", encoding="utf-8-sig", errors="ignore") as f:
        lines = f.readlines()

    header = lines[0] if lines and lines[0].startswith("#EXTM3U") else "#EXTM3U\n"
    if not header.endswith("\n"):
        header += "\n"

    channels = []
    seen_urls = set()
    skipped_blocked = 0
    skipped_duplicates = 0
    skipped_malformed = 0

    parsed = list(parse_playlist(lines))
    # Live channels listed in SEVERAL groups on purpose (e.g. NRT SPORT in "Kurdish Channels" AND in
    # "Sports"): their stream appears with different written groups. Those keep the group the owner
    # wrote instead of being re-categorized by keyword (which would put every copy in one group).
    written_groups = {}
    for e, _x, u in parsed:
        if not vod_type(e):
            written_groups.setdefault(same_stream_key(u.strip()), set()).add(get_group_title(e))
    copies_on_purpose = {k for k, g in written_groups.items() if len(g) > 1}

    # Nothing is removed unless the owner asked for it (--remove): duplicates, blocklisted and malformed
    # entries are KEPT and only listed in the report ("needs your OK").
    flagged = []

    def name_of(e):
        return e.split(",", 1)[-1].strip()

    for extinf_line, extras, url_line in parsed:
        extinf_lower = extinf_line.lower()
        clean_url = url_line.strip()

        if not clean_url.lower().startswith(("http://", "https://", "rtmp://", "rtsp://")):
            skipped_malformed += 1
            flagged.append(("malformed link", name_of(extinf_line), clean_url))
            if remove:
                continue

        elif any(kw in extinf_lower for kw in blocklist):
            skipped_blocked += 1
            flagged.append(("blocklist", name_of(extinf_line), clean_url))
            if remove:
                continue

        # one entry per stream: the same server and path count as the same
        # link even when written with http/https, :80/:443 or a trailing slash.
        # A channel name may repeat freely, as long as the servers differ.
        # A LIVE channel may be listed again in a DIFFERENT group on purpose (e.g. a sports channel
        # copied into "Sports"): the key therefore includes the group written in the playlist.
        # Movies/series (and repeats inside one group) are still one entry per stream.
        url_key = same_stream_key(clean_url)
        if not vod_type(extinf_line):
            url_key = (get_group_title(extinf_line), url_key)
        if url_key in seen_urls:
            skipped_duplicates += 1
            flagged.append(("duplicate link", name_of(extinf_line), clean_url))
            if remove:
                continue
        seen_urls.add(url_key)

        vtype = vod_type(extinf_line)
        if vtype:
            # Movies / series (tvg-type tag): keep the group-title exactly as written,
            # never re-categorize by keyword. They are sorted after all live channels.
            # Their names are curated (e.g. "Title (2006)" for TMDB matching): leave them untouched.
            category = get_group_title(extinf_line)
        else:
            written = get_group_title(extinf_line)
            if written and written not in (UNCATEGORIZED_LABEL, UNCATEGORIZED_KEY, REGROUP_KEY) \
                    and (written in categories or written in fallback):
                # the owner put this channel in a real group (by hand, web form, upload): keep it there.
                # Keyword rules only place channels with no group, an unknown group, Uncategorized or General.
                category = written
            elif same_stream_key(clean_url) in copies_on_purpose and (written in categories or written in fallback):
                category = written
            else:
                category = categorize_channel(extinf_line, categories, url_line)
            if category in (UNCATEGORIZED_KEY, REGROUP_KEY) and fallback:
                # second pass: channels no specific rule placed (Uncategorized) or parked in the catch-all "General"
                second = categorize_channel(extinf_line, fallback, url_line)
                if second != UNCATEGORIZED_KEY:
                    category = second
            display_label = UNCATEGORIZED_LABEL if category == UNCATEGORIZED_KEY else category
            extinf_line = set_group_title(extinf_line, display_label)
            extinf_line = clean_name(extinf_line)
            if category in category_logos:
                extinf_line = apply_default_logo(extinf_line, category_logos[category])

        channels.append({"extinf": extinf_line, "extras": extras, "url": url_line,
                         "category": category, "vod": vtype})

    # Display order = categories.json order, except groups listed in layout["order"]
    # (matching still follows categories.json order, so a group can be matched early but shown later).
    display = list(categories.keys()) + [k for k in fallback if k not in categories]
    for group, rule in layout.get("order", {}).items():
        if group in display and rule.get("after") in display:
            display.remove(group)
            display.insert(display.index(rule["after"]) + 1, group)
    priority = {name: idx for idx, name in enumerate(display)}
    priority[UNCATEGORIZED_KEY] = len(priority)
    sub_rules = {g: [re.compile(r, re.IGNORECASE) for r in rules] for g, rules in layout.get("sort", {}).items()}
    # layout["pin"]: {"GROUP": [regex, ...]} -> channels whose name matches go to the top of the group (rule order = rank),
    # everything else keeps its current order (stable sort, no alphabetical re-sorting).
    # A rule starting with "u:" is matched against the stream URL instead of the name.
    pin_rules = {g: [(r.startswith("u:"), re.compile(r[2:] if r.startswith("u:") else r, re.IGNORECASE)) for r in rules]
                 for g, rules in layout.get("pin", {}).items()}

    # Live channels first (categories.json order, Uncategorized last), then movies, then series.
    vod_first_seen: dict[str, int] = {}
    for ch in channels:
        if ch["vod"]:
            vod_first_seen.setdefault(ch["category"], len(vod_first_seen))
    live_end = len(priority)

    def sort_key(ch):
        name_part = ch["extinf"].split(",", 1)[-1].strip().lower() if sort_alpha else ""
        if ch["vod"]:
            return (live_end + 1 + VOD_RANK[ch["vod"]], vod_first_seen[ch["category"]], "")
        rules = sub_rules.get(ch["category"])
        if rules:
            # same language + same kind of channel stay together, then alphabetical
            nm = ch["extinf"].split(",", 1)[-1].strip()
            idx = next((i for i, r in enumerate(rules) if r.search(nm)), len(rules))
            return (priority.get(ch["category"], live_end), idx, nm.lower())
        pins = pin_rules.get(ch["category"])
        if pins:
            nm = ch["extinf"].split(",", 1)[-1].strip()
            # rank = index of the first matching rule (rules are in order of importance); the rest go after
            pinned = next((i for i, (by_url, r) in enumerate(pins) if r.search(ch["url"] if by_url else nm)), len(pins))
            return (priority.get(ch["category"], live_end), pinned, name_part)
        return (priority.get(ch["category"], live_end), 0, name_part)

    channels.sort(key=sort_key)

    out_lines = [header]
    for ch in channels:
        out_lines.append(ch["extinf"])
        out_lines.extend(ch["extras"])
        out_lines.append(ch["url"])

    with open(output_file, "w", encoding="utf-8") as f:
        f.writelines(out_lines)

    by_cat: dict[str, int] = {}
    for ch in channels:
        by_cat[ch["category"]] = by_cat.get(ch["category"], 0) + 1

    report_path = os.path.splitext(output_file)[0] + "_report.txt"
    with open(report_path, "w", encoding="utf-8") as f:
        f.write(f"M3U Cleaner report - {datetime.now():%Y-%m-%d %H:%M:%S}\n")
        f.write(f"Source: {input_file}\nOutput: {output_file}\n\n")
        f.write(f"Total channels kept:  {len(channels)}\n")
        verb = "removed" if remove else "KEPT, needs your OK"
        f.write(f"Blocked (blocklist):  {skipped_blocked} ({verb})\n")
        f.write(f"Duplicate links:      {skipped_duplicates} ({verb})\n")
        f.write(f"Malformed links:      {skipped_malformed} ({verb})\n\n")
        for cat, count in sorted(by_cat.items(), key=lambda kv: priority.get(kv[0], 999)):
            label = UNCATEGORIZED_LABEL if cat == UNCATEGORIZED_KEY else cat
            f.write(f"  {label}: {count}\n")
        if flagged:
            f.write("\nEntries that would be removed with --remove (nothing was removed without the owner's OK):\n"
                    if not remove else "\nRemoved (--remove):\n")
            for why, nm, u in flagged:
                f.write(f"  [{why}] {nm} | {u}\n")

    log.info(f"Done. Kept {len(channels)} channels -> {output_file}")
    log.info(f"Blocked: {skipped_blocked} | Duplicates: {skipped_duplicates} | Malformed: {skipped_malformed}"
             + (" (removed)" if remove else " (kept - nothing removed without --remove)"))
    log.info(f"Report written to {report_path}")


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Clean, categorize, and deduplicate an M3U playlist.")
    p.add_argument("-i", "--input", default=DEFAULT_INPUT, help=f"Input .m3u file (default: {DEFAULT_INPUT})")
    p.add_argument("-o", "--output", default=DEFAULT_OUTPUT, help=f"Output .m3u file (default: {DEFAULT_OUTPUT})")
    p.add_argument("-b", "--blocklist", default=DEFAULT_BLOCKLIST_FILE, help=f"Blocklist file (default: {DEFAULT_BLOCKLIST_FILE})")
    p.add_argument("-c", "--categories", default=DEFAULT_CATEGORIES_FILE, help=f"Categories JSON file (default: {DEFAULT_CATEGORIES_FILE})")
    p.add_argument("--overwrite", action="store_true", help="Overwrite the input file in place (a .bak backup is made first)")
    p.add_argument("--sort-alpha", action="store_true", help="Sort channels alphabetically within each category")
    p.add_argument("--remove", action="store_true",
                   help="really remove duplicate / blocklisted / malformed entries (ONLY when the owner asked for it); "
                        "without it they are kept and listed in the report")
    return p


def main():
    args = build_arg_parser().parse_args()
    output_file = args.input if args.overwrite else args.output

    if args.overwrite:
        backup = args.input + ".bak"
        try:
            with open(args.input, "r", encoding="utf-8-sig", errors="ignore") as src:
                content = src.read()
            with open(backup, "w", encoding="utf-8") as dst:
                dst.write(content)
            log.info(f"Backup of original saved to {backup}")
        except OSError as e:
            log.warning(f"Could not create backup ({e}); continuing anyway")

    process_playlist(args.input, output_file, args.blocklist, args.categories, args.sort_alpha, args.remove)


if __name__ == "__main__":
    main()
