#!/usr/bin/env bash
# Read-only search for references TO one module FROM every other registered component
# (modules, themes, libraries) of the same Magento project.
#
#   incoming-refs.sh <module-root> [--include-core] [extra fixed string...]
#
# Matches: the PHP namespace (Vendor\Module\ and Vendor\\Module\\), the module id
# (Vendor_Module followed by a non-identifier char: module.xml sequence, Vendor_Module::template,
# Vendor_Module/js/..., ACL ids), the composer package name, and any extra strings given
# (e.g. custom event names, config paths, table names the module owns).
# Magento_* components are skipped unless --include-core is given or the target is Magento_*.
# Theme overrides (app/design/**/Vendor_Module/ directories) are listed separately.

set -uo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
TARGET=$(realpath -e -- "${1:?usage: incoming-refs.sh <module-root> [--include-core] [extra...]}") || exit 1
shift
CORE=0; EXTRA=()
for a in "$@"; do [[ "$a" == --include-core ]] && CORE=1 || EXTRA+=("$a"); done

LIST=$(cd "$TARGET" && bash "$HERE/resolve-module.sh" list) || exit 1
row=$(awk -F'\t' -v t="$TARGET" '$1 == "module" && $3 == t' <<<"$LIST" | head -1)
[[ -n "$row" ]] || { echo "ERROR: $TARGET is not a registered module root" >&2; exit 1; }
NAME=$(cut -f2 <<<"$row"); COMPOSER=$(cut -f6 <<<"$row")
VENDOR=${NAME%%_*}; MOD=${NAME#*_}
[[ "$VENDOR" == Magento ]] && CORE=1
ROOT=$(cd "$TARGET" && bash "$HERE/resolve-module.sh" context | awk -F'\t' '$1 == "project_root" {print $2}')

mapfile -t ROOTS < <(awk -F'\t' -v t="$TARGET" -v core="$CORE" '
    NR > 1 && $3 != t && (core || ($2 !~ /^Magento_/ && $2 !~ /^(frontend|adminhtml)\/Magento\// && $3 !~ /\/vendor\/magento\//)) { print $3 }' <<<"$LIST")
# Project-level places that are not components but commonly reference modules
# (app/etc is skipped: env.php holds secrets and config.php only lists every module).
for extra_dir in app/design dev/tests; do [[ -d "$ROOT/$extra_dir" ]] && ROOTS+=("$ROOT/$extra_dir"); done

PATTERNS=(-e "${VENDOR}\\\\{1,2}${MOD}\\\\" -e "${NAME}([^A-Za-z0-9]|\$)")
[[ "$COMPOSER" != "-" ]] && PATTERNS+=(-e "\"${COMPOSER}\"")
for x in "${EXTRA[@]}"; do PATTERNS+=(-e "$(sed 's/[][\.*^$(){}?+|/]/\\&/g' <<<"$x")"); done

echo "target: $NAME ($TARGET)"
echo "searched components: ${#ROOTS[@]} (core $([[ $CORE -eq 1 ]] && echo included || echo excluded)), patterns: ${#PATTERNS[@]}"

hits=$(grep -rlE "${PATTERNS[@]}" \
        --include='*.php' --include='*.phtml' --include='*.xml' --include='*.js' --include='*.html' \
        --include='*.graphqls' --include='*.json' --include='*.less' --include='*.csv' \
        --exclude-dir=node_modules --exclude-dir=.git -- "${ROOTS[@]}" 2>/dev/null \
      | while read -r f; do [[ "$(realpath "$f")" == "$TARGET"/* ]] || printf '%s\n' "$f"; done | sort -u)

printf '\n## referencing files grouped by owning component\n'
if [[ -z "$hits" ]]; then echo "(none)"; else
    reg=$(awk -F'\t' 'NR > 1 { print length($3) "\t" $3 "\t" $2 }' <<<"$LIST" | sort -rn)
    while read -r f; do
        owner=$(awk -F'\t' -v f="$f" 'index(f, $2 "/") == 1 { print $3; exit }' <<<"$reg")
        printf '%s\t%s\n' "${owner:-project:${f#$ROOT/}}" "${f#$ROOT/}"
    done <<<"$hits" | sort | awk -F'\t' '$1 != prev { print "\n[" $1 "]"; prev = $1 } { print "  " $2 }'
fi

printf '\n## matching lines in configuration files (di/events/module/layout/webapi/requirejs/composer), max 6 per file\n'
if [[ -n "$hits" ]]; then
    grep -E '\.(xml|json)$|requirejs-config\.js$' <<<"$hits" | while read -r f; do
        grep -nE "${PATTERNS[@]}" "$f" 2>/dev/null | head -n 6 | sed -E "s|^|${f#$ROOT/}:|; s/:[[:space:]]+/:/2" | cut -c1-260
    done
else echo "(none)"; fi

printf '\n## PHP/template files: count of matching lines (open them for the exact usage)\n'
if [[ -n "$hits" ]]; then
    grep -E '\.(php|phtml|js|html|graphqls|less|csv)$' <<<"$hits" | grep -v 'requirejs-config\.js$' | while read -r f; do
        printf '%4d  %s\n' "$(grep -cE "${PATTERNS[@]}" "$f")" "${f#$ROOT/}"
    done | sort -rn | head -n 120
else echo "(none)"; fi

printf '\n## theme overrides of this module'"'"'s view files (app/design and theme components)\n'
find "$ROOT/app/design" -mindepth 4 -maxdepth 4 -type d -name "$NAME" 2>/dev/null | sed "s|^$ROOT/||" | while read -r d; do
    printf '%s (%s files)\n' "$d" "$(find "$ROOT/$d" -type f | wc -l)"
done
awk -F'\t' '$1 == "theme" && $3 !~ "/app/design/" { print $3 }' <<<"$LIST" | while read -r t; do
    [[ -d "$t/$NAME" ]] && printf '%s (%s files)\n' "${t#$ROOT/}/$NAME" "$(find "$t/$NAME" -type f | wc -l)"
done
echo "(end)"
