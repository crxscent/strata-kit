#!/bin/sh
# Copy the kit's agent rules and Claude Code skills into a project:  ./install.sh /path/to/your/ea-project
set -e
DST="${1:-.}"
HERE="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$DST/.claude/skills"
cp -R "$HERE/skills/"* "$DST/.claude/skills/"
[ -f "$DST/CLAUDE.md" ] && cat "$HERE/CLAUDE.md" >> "$DST/CLAUDE.md" || cp "$HERE/CLAUDE.md" "$DST/CLAUDE.md"
[ -f "$DST/AGENTS.md" ] || cp "$HERE/AGENTS.md" "$DST/AGENTS.md"
cp "$HERE/LAWS.md" "$HERE/MARKET_CHECKLIST.md" "$DST/"
echo "Strata kit installed in $DST (skills: ea-build ea-test ea-audit market-check)"
echo "Run the tools from the kit folder:  python3 -m strata audit report.htm"
