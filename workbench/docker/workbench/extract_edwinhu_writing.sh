#!/bin/sh
# Extract only the writing skills from a checkout of github.com/edwinhu/workflows
# into a self-contained tree, keeping the repo layout so the skills' own
# relative paths keep working.
#   extract_edwinhu_writing.sh <checkout> <dest>
#
# Taken: writing-general (base register), writing-econ (finance/accounting
#   journal register), ai-anti-patterns (tic catalog), de-ai-revise (revision
#   pass), plus what they run: scripts/prose-audit.py and its two helpers, and
#   the shared writing references they cite.
# Left out: the `writing` orchestrator (bound to the plugin's work/farm
#   harness), legal-register skills, cite-check/pincite/bluebook (remote model
#   APIs), docx builders, every hook, and McCloskey's *Economical Writing*
#   full text (a copyrighted book).
set -eu
src="$1"; dst="$2"
skills="writing-general writing-econ ai-anti-patterns de-ai-revise"

mkdir -p "$dst/skills/writing/references" "$dst/scripts/lib"
for s in $skills; do cp -R "$src/skills/$s" "$dst/skills/$s"; done
for f in elements-of-style.md writing-checks.md formatting.md; do
  cp "$src/skills/writing/references/$f" "$dst/skills/writing/references/$f"
done
cp "$src/scripts/prose-audit.py" "$src/scripts/prose_extract.py" "$dst/scripts/"
cp "$src/scripts/lib/footnote_mask.py" "$dst/scripts/lib/"
cp "$src/README.md" "$dst/UPSTREAM-README.md"

for f in $(find "$dst/skills" -name '*.md'); do
  # the plugin root is now this tree; the skill-toc shell line needs the plugin's own tooling
  sed -i \
    -e "s|\${CLAUDE_PLUGIN_ROOT}|$dst|g" \
    -e '/^!`/d' \
    -e "s|$dst/skills/writing/references/economical-writing-full.md|McCloskey, *Economical Writing* (not bundled: copyrighted)|g" \
    "$f"
done

# Scope the two always-on descriptions so they do not fire on ML papers, where
# the research-writing precedence assigns academic-humanizer instead.
for s in writing-general de-ai-revise; do
  sed -i '0,/^description: "/s//description: "In an RKA research-writing session use this on the empirical (finance, accounting, economics) track only; ML and proposal prose use academic-humanizer. /' \
    "$dst/skills/$s/SKILL.md"
done

cat > "$dst/PROVENANCE.md" <<EOF
Extracted from https://github.com/edwinhu/workflows at $(git -C "$src" rev-parse --short HEAD)
(README states MIT; the repository has no LICENSE file).
Skills: $skills. Edits: plugin-root paths rewritten to $dst, skill-toc lines removed,
the McCloskey full-text reference dropped, and the description of writing-general
and de-ai-revise scoped to the empirical track. No hooks are included.
EOF
python3 "$dst/scripts/prose-audit.py" --help >/dev/null
