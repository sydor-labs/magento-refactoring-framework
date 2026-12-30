#!/usr/bin/env bash
# Read-only inventory of one Magento module for the magento-module-analyzer skill.
#
#   inventory.sh <module-root> [section...]
#
# Sections (default: all): files wiring config deps signals git
# Output is an index for navigation, not evidence: every line points at a file:line that
# must be read before anything is written about it. Long sections are truncated (MAX_LINES).

set -uo pipefail

MAX_LINES=${MAX_LINES:-150}
MODULE=$(realpath -e -- "${1:?usage: inventory.sh <module-root> [section...]}") || exit 1
shift
[[ -f "$MODULE/registration.php" ]] || { echo "ERROR: $MODULE has no registration.php" >&2; exit 1; }
SECTIONS=${*:-files wiring config deps signals git}

cd "$MODULE" || exit 1

cap() {
    local n=0 line
    while IFS= read -r line; do
        n=$((n + 1))
        (( n <= MAX_LINES )) && printf '%s\n' "$line"
    done
    (( n == 0 )) && printf '(none)\n'
    (( n > MAX_LINES )) && printf '... truncated: %d more lines (re-run the grep narrowed, or raise MAX_LINES)\n' $((n - MAX_LINES))
    return 0
}

# Every file below the module, excluding dependency/build directories a module may carry.
files() {
    find . \( -name node_modules -o -name .git -o -name vendor \) -prune -o -type f -print 2>/dev/null \
        | sed 's|^\./||' | LC_ALL=C sort
}

# grep -n over a file set; prints path:line:text with the text trimmed.
gx() {
    local pattern=$1; shift
    [[ $# -eq 0 ]] && return 0
    grep -nHE -- "$pattern" "$@" 2>/dev/null | sed -E 's/:[[:space:]]+/:/; s/^([^:]+:[0-9]+:)[[:space:]]*/\1/' | grep -vE '^[^:]+:[0-9]+:<!--' | cut -c1-240
}

section() { printf '\n## %s\n' "$1"; }

ALL=$(files)
of() { grep -E "$1" <<<"$ALL" || true; }          # file subset by regex on the relative path
arr() { mapfile -t "$1" < <(of "$2"); }

for s in $SECTIONS; do case $s in

files)
    section "files: counts by directory (depth 2) and extension"
    awk -F/ '{ d = (NF > 2 ? $1 "/" $2 : (NF == 2 ? $1 : ".")); c[d]++ } END { for (k in c) printf "%5d  %s\n", c[k], k }' <<<"$ALL" | sort -k2
    printf -- '--\n'
    sed -nE 's/.*\.([A-Za-z0-9]+)$/\1/p' <<<"$ALL" | sort | uniq -c | sort -rn | awk '{printf "%5d  .%s\n", $1, $2}'
    section "files: configuration (etc/)"
    of '^etc/' | cap
    section "files: entry points by convention"
    of '^(Controller|Console|Cron|Observer|Plugin|Api|Setup|Ui|ViewModel|CustomerData|Model/Resolver|Consumer|Queue|MessageQueue|Indexer|Webapi)/' \
        | awk -F/ '{ k = $1 ($1 == "Model" ? "/" $2 : ""); c[k]++; if (c[k] <= 12) l[k] = l[k] "\n    " $0 } END { for (k in c) printf "%s (%d files)%s\n", k, c[k], l[k] (c[k] > 12 ? "\n    ..." : "") }' \
        | cap
    section "files: view (layout, ui_component, templates, js, requirejs)"
    of '^view/' | grep -E '(layout|ui_component)/.*\.xml$|requirejs-config\.js$|\.phtml$|\.html$|web/js/.*\.js$|\.graphqls$' \
        | awk '{ split($0, p, "/"); area = p[2]; kind = ($0 ~ /\.phtml$/ ? "template" : $0 ~ /\.html$/ ? "ko-template" : $0 ~ /\/js\// ? "js" : $0 ~ /requirejs/ ? "requirejs" : p[3]); print area " " kind ": " $0 }' \
        | cap
    section "files: tests and docs"
    of '(^|/)(Test|tests)/' | awk -F/ '{ k = $1 "/" $2; c[k]++ } END { for (k in c) printf "%5d  %s\n", c[k], k }' | sort -k2
    of '(^|/)(README|CHANGELOG|module)\.md$|\.md$' | grep -v -E '(^|/)(Test|tests)/' | cap
    ;;

wiring)
    arr DI '^etc/([a-z_]+/)?di\.xml$'
    section "wiring: di.xml (preference / plugin / virtualType / type)"
    gx '<(preference|plugin|virtualType)[[:space:]]|<type[[:space:]]+name=' "${DI[@]}" | cap
    section "wiring: CLI commands registered in CommandList"
    gx 'CommandList|<item[^>]+xsi:type="object"[^>]*>[^<]*Command' "${DI[@]}" | grep -iE 'command' | cap
    arr EV '^etc/([a-z_]+/)?events\.xml$'
    section "wiring: events.xml observers"
    gx '<event[[:space:]]|<observer[[:space:]]' "${EV[@]}" | cap
    arr CR '^etc/(crontab|cron_groups)\.xml$'
    section "wiring: cron"
    gx '<job[[:space:]]|<schedule>|<config_path>|<group[[:space:]]' "${CR[@]}" | cap
    arr RT '^etc/([a-z_]+/)?routes\.xml$'
    section "wiring: routes (area/routes.xml)"
    gx '<router[[:space:]]|<route[[:space:]]|<module[[:space:]]' "${RT[@]}" | cap
    arr WA '^etc/webapi(_async)?\.xml$'
    section "wiring: webapi.xml"
    gx '<route[[:space:]]|<service[[:space:]]|<resource[[:space:]]' "${WA[@]}" | cap
    arr GQ '\.graphqls$'
    section "wiring: GraphQL resolvers"
    gx '@resolver|^(type|extend type|interface|input)[[:space:]]' "${GQ[@]}" | cap
    arr MQ '^etc/(communication|queue|queue_consumer|queue_topology|queue_publisher)\.xml$'
    section "wiring: message queues"
    gx '<topic[[:space:]]|<consumer[[:space:]]|<publisher[[:space:]]|<exchange[[:space:]]|<binding[[:space:]]|<connection[[:space:]]' "${MQ[@]}" | cap
    arr IX '^etc/(indexer|mview)\.xml$'
    section "wiring: indexers / mview"
    gx '<indexer[[:space:]]|<view[[:space:]]|<table[[:space:]]' "${IX[@]}" | cap
    arr EA '^etc/extension_attributes\.xml$'
    section "wiring: extension attributes"
    gx '<extension_attributes[[:space:]]|<attribute[[:space:]]' "${EA[@]}" | cap
    arr RJ 'requirejs-config\.js$'
    section "wiring: requirejs-config (map / mixins / paths / shim)"
    gx "mixins|map[[:space:]]*:|paths[[:space:]]*:|shim[[:space:]]*:|'[A-Za-z_]+/js/[^']+'[[:space:]]*:" "${RJ[@]}" | cap
    arr SX '^etc/frontend/sections\.xml$'
    section "wiring: customer-data sections invalidated by actions"
    gx '<action[[:space:]]|<section[[:space:]]' "${SX[@]}" | cap
    arr LY '^view/[a-z_]+/layout/.*\.xml$'
    section "wiring: layout handles touched (file names) and referenced blocks/containers"
    printf '%s\n' "${LY[@]}" | sed -E 's|^view/([a-z_]+)/layout/(.*)\.xml$|\1: \2|' | cap
    gx '<(referenceBlock|referenceContainer|move|remove)[[:space:]]|<block[[:space:]][^>]*class=' "${LY[@]}" | cap
    arr PHP '\.php$'
    section "wiring: events dispatched by PHP code"
    gx "dispatch\([[:space:]]*['\"]" "${PHP[@]}" | grep -vE '(^|/)Test/' | cap
    ;;

config)
    arr SY '^etc/adminhtml/system\.xml$|^etc/adminhtml/system/.*\.xml$'
    section "config: system.xml paths (section/group/field) with scope flags"
    if [[ ${#SY[@]} -gt 0 ]]; then
        perl -0777 -ne '
            my ($sec, @g, $dep) = ("?");
            while (/<(section|group|field)\b([^>]*)>|<\/(group|depends)>|<(depends)>|<config_path>([^<]*)</g) {
                my $line = 1 + (substr($_, 0, $-[0]) =~ tr/\n//);
                my ($open, $attrs, $close, $dopen, $cp) = ($1, $2, $3, $4, $5);
                if ($dopen)                { $dep = 1; next }
                if ($close)                { $close eq "depends" ? ($dep = 0) : pop @g; next }
                if (defined $cp)           { print "$ARGV:$line: config_path override -> $cp\n"; next }
                my ($id) = $attrs =~ /\bid="([^"]+)"/ or next;
                if ($open eq "section")    { $sec = $id; @g = (); next }
                if ($open eq "group")      { push @g, $id unless $attrs =~ m{/\s*$}; next }
                next if $dep;
                my $sc = join "", map { $attrs =~ /\bshowIn$_="1"/ ? substr($_, 0, 1) : "-" } qw(Default Website Store);
                my ($canRestore) = $attrs =~ /\bcanRestore="1"/ ? (" canRestore") : ("");
                print "$ARGV:$line: ", join("/", $sec, @g, $id), "  scopes=$sc$canRestore\n";
            }
        ' "${SY[@]}" | cap
        echo "(scopes: D/W/S = showInDefault/showInWebsite/showInStore on the field tag)"
    fi
    arr CF '^etc/config\.xml$'
    section "config: config.xml defaults (first lines)"
    [[ ${#CF[@]} -gt 0 ]] && sed -n '1,80p' "${CF[@]}" | grep -vE '^\s*$|<\?xml|<!--|-->' | cap
    arr AC '^etc/acl\.xml$'
    section "config: ACL resources"
    gx '<resource[[:space:]]' "${AC[@]}" | cap
    arr MN '^etc/adminhtml/menu\.xml$'
    section "config: admin menu"
    gx '<add[[:space:]]|<update[[:space:]]|<remove[[:space:]]' "${MN[@]}" | cap
    arr DB '^etc/db_schema(_whitelist)?\.json$|^etc/db_schema\.xml$'
    section "config: declarative schema tables / constraints / indexes"
    gx '<table[[:space:]]|<constraint[[:space:]]|<index[[:space:]]|referenceTable=' "${DB[@]}" | grep -v whitelist | cap
    arr SP '^Setup/'
    section "config: setup scripts and patches"
    printf '%s\n' "${SP[@]}" | sed '/^$/d' | cap
    arr OT '^etc/[^/]+\.xml$'
    section "config: other etc/*.xml (non-standard or less common files)"
    printf '%s\n' "${OT[@]}" | grep -vE '/(module|di|config|acl|events|crontab|cron_groups|routes|webapi|webapi_async|communication|queue|queue_consumer|queue_topology|queue_publisher|indexer|mview|extension_attributes|db_schema)\.xml$' | sed '/^$/d' | cap
    ;;

deps)
    section "deps: module.xml (name, setup_version, sequence)"
    grep -nE '<module[[:space:]]|setup_version|<sequence' etc/module.xml 2>/dev/null | cap
    section "deps: composer.json require / suggest"
    [[ -f composer.json ]] && perl -0777 -ne '
        for my $k (qw(name type version require require-dev suggest)) {
            if (/"\Q$k\E"\s*:\s*(\{[^}]*\}|"[^"]*")/s) { (my $v = $1) =~ s/\s+/ /g; print "$k: $v\n" }
        }
        print "autoload: $1\n" if /"autoload"\s*:\s*(\{.*?\}\s*\})/s;
    ' composer.json
    section "deps: Vendor\\Module namespaces referenced (PHP use/FQCN + XML + templates), excluding self"
    self=$(perl -ne 'print "$1\\$2" if /[\x27"]([A-Za-z0-9]+)_([A-Za-z0-9]+)[\x27"]/' registration.php | head -1)
    printf 'self namespace: %s\n' "$self"
    mapfile -t SRC < <(of '\.(php|phtml|xml|graphqls)$' | grep -vE '(^|/)Test/')
    if [[ ${#SRC[@]} -gt 0 ]]; then
        perl -ne 'print "$1\\$2\n" while /(?<![\\\w])\\?([A-Z][A-Za-z0-9]*)\\{1,2}([A-Z][A-Za-z0-9]*)\\{1,2}[A-Z]/g' "${SRC[@]}" 2>/dev/null \
            | grep -vxF "$self" | sort | uniq -c | sort -rn | cap
    fi
    section "deps: module ids referenced as strings (Vendor_Module) outside self"
    selfid=${self/\\/_}
    if [[ ${#SRC[@]} -gt 0 ]]; then
        grep -ohE "\b[A-Z][A-Za-z0-9]+_[A-Z][A-Za-z0-9]+(::|/)" "${SRC[@]}" 2>/dev/null | sed -E 's#(::|/)$##' \
            | grep -vxF "$selfid" | sort | uniq -c | sort -rn | cap
    fi
    echo "(compare against module.xml <sequence> and composer require: a used-but-undeclared module is an implicit dependency; Magento\\Framework is a library, not a module)"
    ;;

signals)
    mapfile -t P < <(of '\.(php|phtml)$' | grep -vE '(^|/)Test/')
    section "signals: ObjectManager direct use"
    gx 'ObjectManager::getInstance|ObjectManagerInterface' "${P[@]}" | cap
    section "signals: direct DB access / transactions"
    gx 'getConnection\(|beginTransaction|insertOnDuplicate|insertMultiple|insertArray|->query\(|->exec\(|GET_LOCK|FOR UPDATE|forUpdate\(' "${P[@]}" | cap
    section "signals: locking / concurrency"
    gx 'LockManagerInterface|flock\(|->lock\(|->unlock\(|isLocked\(' "${P[@]}" | cap
    section "signals: HTTP / external clients"
    gx 'GuzzleHttp|Curl\b|curl_init|HTTP\\Client|Laminas\\Http|Zend\\Http|ClientFactory|file_get_contents\([[:space:]]*["\x27]https?:|SoapClient|Google\\|Aws\\' "${P[@]}" | cap
    section "signals: serialization / hashing / encryption"
    gx '\b(un)?serialize\(|SerializerInterface|Json::|md5\(|sha1\(|hash\(|crc32\(|EncryptorInterface|->encrypt\(|->decrypt\(' "${P[@]}" | cap
    section "signals: caching"
    gx 'CacheInterface|FrontendPool|TypeListInterface|->cleanType\(|cache_tags|getIdentities|IdentityInterface|->invalidate\(' "${P[@]}" | cap
    section "signals: request input, ACL and CSRF"
    gx 'ADMIN_RESOURCE|_isAllowed|CsrfAwareActionInterface|HttpPostActionInterface|HttpGetActionInterface|getParam\(|getPostValue\(|getContent\(\)' "${P[@]}" | cap
    section "signals: store / scope handling"
    gx 'ScopeInterface::SCOPE_|StoreManagerInterface|setCurrentStore|emulateAreaCode|startEnvironmentEmulation|getStoreId\(\)' "${P[@]}" | cap
    section "signals: logging"
    gx 'LoggerInterface|->critical\(|->error\(|->warning\(' "${P[@]}" | cap
    of '^etc/([a-z_]+/)?di\.xml$' | while read -r f; do gx 'Logger|Handler|fileName' "$f"; done | cap
    section "signals: generated-code dependencies (Factory / Proxy / Interceptor / ExtensionInterface)"
    cat -- "${P[@]}" 2>/dev/null \
        | grep -oE '(\\?\b[A-Z][A-Za-z0-9]*\\)*[A-Z][A-Za-z0-9]*(Factory|\\Proxy|Interceptor|ExtensionInterface)\b' \
        | sed -E 's/^\\//' | sort | uniq -c | sort -rn | cap
    of '^etc/([a-z_]+/)?di\.xml$' | while read -r f; do gx '\\Proxy' "$f"; done | cap
    section "signals: markers left by authors"
    gx '@deprecated|TODO|FIXME|HACK|XXX|workaround|@see|phpcs:ignore|@SuppressWarnings' "${P[@]}" | cap
    ;;

git)
    section "git"
    if git rev-parse --git-dir >/dev/null 2>&1; then
        printf 'repo_root: %s\n' "$(git rev-parse --show-toplevel)"
        printf 'head: %s\n' "$(git log -1 --format='%H %cd' --date=short)"
        printf 'last_module_commit: %s\n' "$(git log -1 --format='%h %cd %s' --date=short -- . 2>/dev/null)"
        printf 'module_commits_total: %s\n' "$(git rev-list --count HEAD -- . 2>/dev/null)"
        if git check-ignore -q module.md 2>/dev/null; then echo "module.md: IGNORED by git (documentation will not be versioned)"; else echo "module.md: not ignored by git"; fi
        git ls-files --error-unmatch module.md >/dev/null 2>&1 && echo "module.md: committed" || echo "module.md: not committed"
        dirty=$(git status --porcelain -- . 2>/dev/null | head -n 30)
        [[ -n "$dirty" ]] && { echo "uncommitted changes in module (analysis reflects the working tree):"; printf '%s\n' "$dirty"; }
        echo "recent module history:"
        git log -8 --format='  %h %cd %s' --date=short -- . 2>/dev/null
    else
        echo "not a git repository (module may be under an untracked vendor directory)"
    fi
    [[ -f module.md ]] && printf 'existing module.md: %s lines, generated-from line: %s\n' "$(wc -l < module.md)" "$(grep -m1 -iE 'source revision|commit' module.md | cut -c1-160)"
    ;;

*) echo "unknown section: $s (expected: files wiring config deps signals git)" >&2 ;;
esac; done
