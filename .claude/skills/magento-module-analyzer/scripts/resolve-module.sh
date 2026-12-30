#!/usr/bin/env bash
# Read-only Magento project / module resolver for the magento-module-analyzer skill.
#
#   resolve-module.sh context         project root, Magento + PHP constraints, git revision
#   resolve-module.sh list            every registered component (TSV)
#   resolve-module.sh find <arg>      candidate modules for a name, Vendor/Module, composer name or path (TSV)
#
# Registry sources, in Magento's own order: app/etc/registration_globlist.php patterns,
# then vendor/composer/autoload_files.php. Falls back to a bounded find when neither exists.
# Set MAGENTO_ROOT to skip project-root discovery.
#
# list/find columns: match type name root location status composer_name note
#   type     module | theme | language | library | setup
#   location app/code | vendor | other (inside project) | external (outside project, e.g. symlinked path repo)
#   status   enabled | disabled | not-installed (absent from app/etc/config.php) | unknown (no config.php)
# find exit codes: 0 = at least one exact match, 2 = only suggestions, 1 = nothing found.

set -uo pipefail

die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

find_root() {
    if [[ -n "${MAGENTO_ROOT:-}" ]]; then
        [[ -d "$MAGENTO_ROOT/app/etc" ]] || die "MAGENTO_ROOT=$MAGENTO_ROOT has no app/etc"
        realpath -e -- "$MAGENTO_ROOT"; return
    fi
    local dir; dir=$(realpath -e -- "${1:-.}")
    while [[ "$dir" != "/" ]]; do
        if [[ -d "$dir/app/etc" && ( -f "$dir/bin/magento" || -f "$dir/app/etc/di.xml" ) ]]; then
            printf '%s\n' "$dir"; return
        fi
        dir=$(dirname "$dir")
    done
    die "no Magento project root (app/etc + bin/magento) found above ${1:-$(pwd -P)}; set MAGENTO_ROOT"
}

# A module path argument locates its own project, so the skill works from any cwd.
start="."
if [[ "${1:-}" == find && -n "${2:-}" ]]; then
    a="${2/#\~/$HOME}"
    [[ -d "$a" ]] && start="$a"
fi
ROOT=$(find_root "$start") || exit 1
VENDOR_DIR="$ROOT/vendor"
if [[ -f "$ROOT/composer.json" ]]; then
    vd=$(perl -0777 -ne 'print $1 if /"vendor-dir"\s*:\s*"([^"]+)"/' "$ROOT/composer.json")
    [[ -n "$vd" ]] && VENDOR_DIR="$ROOT/$vd"
fi

# Prints one registration.php path per line (absolute, unresolved).
registration_files() {
    local found=0
    if [[ -f "$ROOT/app/etc/registration_globlist.php" ]]; then
        found=1
        local pattern f
        while IFS= read -r pattern; do
            for f in $ROOT/$pattern; do [[ -f "$f" ]] && printf '%s\n' "$f"; done
        done < <(perl -ne 'print "$1\n" while /\x27([^\x27]*registration\.php)\x27/g' "$ROOT/app/etc/registration_globlist.php")
    else
        for f in "$ROOT"/app/code/*/*/registration.php "$ROOT"/app/design/*/*/*/registration.php "$ROOT"/app/i18n/*/*/registration.php; do
            [[ -f "$f" ]] && printf '%s\n' "$f"
        done
    fi
    if [[ -f "$VENDOR_DIR/composer/autoload_files.php" ]]; then
        found=1
        VD="$VENDOR_DIR" BD="$ROOT" perl -ne '
            next unless /registration\.php/;
            if (/\$vendorDir\s*\.\s*\x27([^\x27]+)\x27/) { print "$ENV{VD}$1\n" }
            elsif (/\$baseDir\s*\.\s*\x27([^\x27]+)\x27/) { print "$ENV{BD}$1\n" }
        ' "$VENDOR_DIR/composer/autoload_files.php"
    fi
    if [[ $found -eq 0 && -d "$VENDOR_DIR" ]]; then
        find "$VENDOR_DIR" -mindepth 3 -maxdepth 6 -name registration.php \
            -not -path '*/Test/*' -not -path '*/tests/*' -not -path '*/_files/*' 2>/dev/null
    fi
}

# Reads registration.php paths on stdin, prints unsorted TSV rows (without the match column).
parse_registrations() {
    local config="$ROOT/app/etc/config.php"
    ROOT="$ROOT" CONFIG="$config" perl -e '
        use strict; use warnings;
        my $root = $ENV{ROOT};
        my %status; my $have_config = -f $ENV{CONFIG};
        if ($have_config && open my $c, "<", $ENV{CONFIG}) {
            my $txt = do { local $/; <$c> };
            $status{$1} = $2 ? "enabled" : "disabled" while $txt =~ /\x27([A-Za-z0-9]+_[A-Za-z0-9]+)\x27\s*=>\s*([01])/g;
        }
        my %seen;
        while (my $file = <STDIN>) {
            chomp $file; next unless -f $file;
            my $src = do { open my $fh, "<", $file or next; local $/; <$fh> };
            my $dir = $file; $dir =~ s{/[^/]+$}{};
            while ($src =~ /ComponentRegistrar::register\s*\(\s*(?:\\?[\w\\]*?)ComponentRegistrar::(MODULE|THEME|LANGUAGE|LIBRARY|SETUP)\s*,\s*[\x27"]([^\x27"]+)[\x27"]\s*,\s*([^)]*?)\s*\)/g) {
                my ($type, $name, $expr) = (lc $1, $2, $3);
                my $note = $expr eq "__DIR__" ? "" : "registration dir expression: $expr";
                my $real = `realpath -e -- \Q$dir\E 2>/dev/null`; chomp $real; $real ||= $dir;
                next if $seen{"$type|$name|$real"}++;
                my $loc;
                if    (index("$dir/", "$root/app/code/") == 0) { $loc = "app/code" }
                elsif (index("$dir/", "$root/vendor/") == 0)   { $loc = "vendor" }
                elsif (index("$real/", "$root/") == 0)         { $loc = "other" }
                else                                            { $loc = "external" }
                $loc = "$loc (symlink -> $real)" if $real ne $dir && $loc ne "external";
                my $st = $type ne "module" ? "-" : !$have_config ? "unknown" : ($status{$name} // "not-installed");
                my $composer = "-";
                if (-f "$dir/composer.json") {
                    my $j = do { open my $cj, "<", "$dir/composer.json"; local $/; <$cj> } // "";
                    $composer = $1 if $j =~ /"name"\s*:\s*"([^"]+)"/;
                }
                print join("\t", $type, $name, $real, $loc, $st, $composer, $note || "-"), "\n";
            }
        }
    '
}

registry() { registration_files | parse_registrations | sort -t$'\t' -k1,1 -k2,2; }

HEADER=$'match\ttype\tname\troot\tlocation\tstatus\tcomposer_name\tnote'

cmd=${1:-}
case "$cmd" in
context)
    printf 'project_root\t%s\n' "$ROOT"
    if [[ -f "$ROOT/composer.lock" ]]; then
        perl -0777 -ne '
            while (/"name"\s*:\s*"(magento\/(?:product-(?:community|enterprise)-edition|magento2-base|framework))"\s*,\s*"version"\s*:\s*"([^"]+)"/g) { print "locked\t$1\t$2\n" }
        ' "$ROOT/composer.lock"
    fi
    if [[ -f "$ROOT/composer.json" ]]; then
        perl -0777 -ne '
            print "php_constraint\t$1\n" if /"require"\s*:\s*\{[^}]*?"php"\s*:\s*"([^"]+)"/s;
            print "php_platform\t$1\n" if /"platform"\s*:\s*\{[^}]*?"php"\s*:\s*"([^"]+)"/s;
            print "root_package\t$1\n" if /"name"\s*:\s*"([^"]+)"/;
        ' "$ROOT/composer.json"
    fi
    [[ -f "$ROOT/app/etc/config.php" ]] || printf 'warning\tapp/etc/config.php missing - module enable status unknown\n'
    if git -C "$ROOT" rev-parse --git-dir >/dev/null 2>&1; then
        printf 'git_head\t%s\n' "$(git -C "$ROOT" log -1 --format='%H %cd' --date=short 2>/dev/null)"
        printf 'git_branch\t%s\n' "$(git -C "$ROOT" rev-parse --abbrev-ref HEAD 2>/dev/null)"
    else
        printf 'git\tnot a git repository\n'
    fi
    for f in CLAUDE.md .claude/CLAUDE.md CLAUDE.local.md AGENTS.md; do
        [[ -f "$ROOT/$f" ]] && printf 'instructions\t%s\n' "$ROOT/$f"
    done
    ;;
list)
    printf '%s\n' "${HEADER#match$'\t'}"
    registry
    ;;
find)
    shift
    arg="${*:-}"
    arg="${arg%/}"
    [[ -n "$arg" ]] || die "usage: resolve-module.sh find <Vendor_Module | Vendor/Module | composer/name | path>"
    reg=$(registry | awk -F'\t' '$1 == "module"')
    printf '%s\n' "$HEADER"
    exact=""

    # Path form: an existing directory (relative to cwd, then to the project root).
    path=""
    expanded="${arg/#\~/$HOME}"
    if [[ -d "$expanded" ]]; then path=$(realpath -e -- "$expanded")
    elif [[ -d "$ROOT/$expanded" ]]; then path=$(realpath -e -- "$ROOT/$expanded"); fi
    if [[ -n "$path" ]]; then
        dir="$path"
        while :; do
            row=$(awk -F'\t' -v d="$dir" '$3 == d' <<<"$reg")
            if [[ -n "$row" ]]; then
                if [[ "$dir" == "$path" ]]; then
                    exact+="path"$'\t'"$row"$'\n'
                else
                    exact+=$(awk -F'\t' -v p="$path" 'BEGIN{OFS="\t"} {$7 = "given path is inside the module: " p; print "path-inside", $0}' <<<"$row")$'\n'
                fi
                break
            fi
            if [[ -f "$dir/registration.php" ]]; then
                # Has a registration.php that the registry does not load: report, never auto-accept.
                unl=$(printf '%s\n' "$dir/registration.php" | parse_registrations | awk -F'\t' '$1 == "module"')
                if [[ -n "$unl" ]]; then
                    exact+=$(awk -F'\t' 'BEGIN{OFS="\t"} {$7 = "NOT in Magento registry (globlist/autoload_files) - not loaded by Magento"; print "path-unregistered", $0}' <<<"$unl")$'\n'
                    break
                fi
            fi
            [[ "$dir" == "/" || "$dir" == "$ROOT" ]] && break
            dir=$(dirname "$dir")
        done
    fi

    if [[ -z "$exact" ]]; then
        name=""
        if [[ "$arg" =~ ^[A-Za-z0-9]+_[A-Za-z0-9]+$ ]]; then name="$arg"
        elif [[ "$arg" =~ ^([A-Za-z0-9]+)/([A-Za-z0-9]+)$ ]]; then name="${BASH_REMATCH[1]}_${BASH_REMATCH[2]}"; fi
        if [[ -n "$name" ]]; then
            exact+=$(awk -F'\t' -v n="$name" '$2 == n {print "name\t" $0}' <<<"$reg")
        fi
        if [[ -z "$exact" && "$arg" == */* ]]; then
            exact+=$(awk -F'\t' -v n="$arg" '$6 == n {print "composer\t" $0}' <<<"$reg")
        fi
    fi

    if [[ -n "${exact//[$'\n']/}" ]]; then
        printf '%s\n' "$exact" | sed '/^$/d'
        exit 0
    fi

    # Suggestions only: case-insensitive name equality, then substring on name or composer name.
    needle=$(tr '[:upper:]' '[:lower:]' <<<"${arg//\//_}")
    needle="${needle##*/}"
    sugg=$(awk -F'\t' -v n="$needle" -v raw="$(tr '[:upper:]' '[:lower:]' <<<"$arg")" '
        { ln = tolower($2); lc = tolower($6) }
        ln == n { print "suggest-case\t" $0; next }
        index(ln, n) || index(lc, raw) || index(ln, raw) { print "suggest-partial\t" $0 }
    ' <<<"$reg" | head -n 25)
    if [[ -n "$sugg" ]]; then printf '%s\n' "$sugg"; exit 2; fi
    exit 1
    ;;
*)
    die "usage: resolve-module.sh context | list | find <argument>"
    ;;
esac
