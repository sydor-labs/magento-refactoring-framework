#!/usr/bin/env bash
# Read-only mechanical check of a generated module.md against the codebase.
#
#   verify-doc.sh <module-root> [doc-path]      (doc defaults to <module-root>/module.md)
#
# Checks every `backticked` reference that is mechanically checkable:
#   - file/dir paths (relative to the module root, then the project root)
#   - PHP class names: FQCNs of the target or any registered module (via composer psr-4), Magento\Framework
#   - Class::method / File.php::method references (method must be declared in that file)
# Prints MISSING lines (exit 1 if any), a count of OK/UNCHECKED, and lines that look like secrets.
# A clean result proves references exist, not that the prose about them is right.
# VERIFY_DEBUG=1 prints the verdict for every reference on stderr.

set -uo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
MODULE=$(realpath -e -- "${1:?usage: verify-doc.sh <module-root> [doc]}") || exit 1
DOC=${2:-$MODULE/module.md}
[[ -f "$DOC" ]] || { echo "ERROR: $DOC not found" >&2; exit 1; }
ROOT=$(cd "$MODULE" && bash "$HERE/resolve-module.sh" context | awk -F'\t' '$1 == "project_root" {print $2}')
LIST=$(cd "$MODULE" && bash "$HERE/resolve-module.sh" list | awk -F'\t' '$1 == "module" { print $2 "\t" $3 }')

MODULE="$MODULE" ROOT="$ROOT" LIST="$LIST" perl -e '
    use strict; use warnings;
    my ($mod, $root) = @ENV{qw(MODULE ROOT)};
    my %modroot = map { split /\t/ } grep { length } split /\n/, $ENV{LIST};
    my $doc = do { local $/; open my $f, "<", $ARGV[0] or die; <$f> };
    $doc =~ s/^```.*?^```//gms;                         # fenced blocks are diagrams/examples, not references

    my %psr; # "Vendor\Module\" => [base dirs]
    sub psr4_for {
        my ($vendor, $m) = @_;
        my $name = "${vendor}_$m"; my $dir = $modroot{$name} or return;
        my $key = "$vendor\\$m\\";
        return @{ $psr{$key} } if $psr{$key};
        my @bases;
        if (open my $c, "<", "$dir/composer.json") {
            my $j = do { local $/; <$c> };
            while ($j =~ /"((?:[^"\\]|\\.)*)"\s*:\s*(?:"([^"]*)"|\[([^\]]*)\])/g) {
                my ($ns, $one, $many) = ($1, $2, $3); (my $n = $ns) =~ s/\\\\/\\/g;
                next unless $n eq $key;
                push @bases, defined $one ? $one : ($many =~ /"([^"]*)"/g);
            }
        }
        @bases = ("") unless @bases;
        $psr{$key} = [ map { my $b = $_; $b =~ s{/?$}{/} if length $b; "$dir/$b" } @bases ];
        return @{ $psr{$key} };
    }
    sub class_file {
        my $fqcn = shift; $fqcn =~ s/^\\//; $fqcn =~ s/\\\\/\\/g;
        my @p = split /\\/, $fqcn; return (undef, "unchecked") if @p < 2;
        if ($p[0] eq "Magento" && $p[1] eq "Framework") {
            my $f = "$root/vendor/magento/framework/" . join("/", @p[2..$#p]) . ".php";
            return -f $f ? ($f, "ok") : (undef, "missing");
        }
        my @bases = psr4_for($p[0], $p[1]) or return (undef, "unchecked");
        for my $b (@bases) { my $f = $b . join("/", @p[2..$#p]) . ".php"; return ($f, "ok") if -f $f }
        # generated classes (Factory, Proxy, Interceptor, ExtensionInterface) never exist in source
        return (undef, "generated") if $fqcn =~ /(Factory|\\Proxy|Interceptor|Extension|ExtensionInterface)$/;
        return (undef, "missing");
    }
    sub short_file {   # unique PHP file named <Short>.php inside the module
        my $short = shift;
        my @hits = grep { !m{/Test/} } split /\n/, `find \Q$mod\E -name \Q$short\E.php -not -path "*/node_modules/*" 2>/dev/null`;
        return @hits == 1 ? $hits[0] : undef;
    }
    sub path_ok {
        my $p = shift; $p =~ s/:\d+(-\d+)?$//;
        return -e "$mod/$p" || -e "$root/$p" || ($p =~ m{^/} && -e $p);
    }
    sub has_method { my ($f, $m) = @_; open my $h, "<", $f or return 0; local $/; my $s = <$h>; return $s =~ /function\s+&?\Q$m\E\s*\(/ }

    my (%seen, @missing, $ok, $unchecked);
    while ($doc =~ /`([^`\n]+)`/g) {
        my $t = $1; next if $seen{$t}++;
        $t =~ s/\(\)$//; $t =~ s/\(.*\)$//;
        my $res = "";
        if ($t =~ /^([\w\\\/.\-]+?)::(\w+)$/) {                       # X::method
            my ($cls, $meth) = ($1, $2);
            my $file;
            if ($cls =~ m{\.php$})              { $file = -f "$mod/$cls" ? "$mod/$cls" : -f "$root/$cls" ? "$root/$cls" : undef }
            elsif ($cls =~ /\\/)                { my $st; ($file, $st) = class_file($cls); $res = "missing: class file not found" if $st eq "missing" }
            elsif ($cls =~ /^[A-Z]\w*$/)        { $file = short_file($cls) }
            if ($res)                           { }
            elsif (!$file)                      { $res = $cls =~ /^[A-Z_]+$/ ? "skip" : "unchecked" }   # CONSTANT::x or ambiguous
            elsif ($meth =~ /^[A-Z_0-9]+$/)     { $res = "ok" }                                         # class constant
            else                                { $res = has_method($file, $meth) ? "ok" : "missing: no function $meth() in " . ($file =~ s{^\Q$root\E/}{}r) }
        }
        elsif ($t =~ /^\\?[A-Z]\w*(\\{1,2}[A-Z]\w*)+$/) {                # FQCN
            my (undef, $st) = class_file($t);
            $res = $st eq "missing" ? "missing: class file not found" : $st eq "ok" ? "ok" : "unchecked";
        }
        elsif ($t =~ m{^(\./)?[\w.\-]+(/[\w.\-*{}]+)+/?(:\d+(-\d+)?)?$} && $t !~ /\*|\{/ && $t =~ m{\.\w+(:\d+(-\d+)?)?$|/$}) {   # path
            next if $t =~ m{^\w+/\w+$} && $t !~ /\./;                    # config path or composer name, not a file
            $res = path_ok($t) ? "ok" : "missing: path not found";
        }
        else { next }
        next if $res eq "skip";
        print STDERR "DEBUG $res <= $t\n" if $ENV{VERIFY_DEBUG};
        if ($res eq "ok") { $ok++ } elsif ($res eq "unchecked") { $unchecked++ } else { push @missing, "MISSING  `$t`  ($res)" }
    }
    print "$_\n" for @missing;
    printf "references: %d ok, %d missing, %d unchecked (external or ambiguous)\n", $ok // 0, scalar @missing, $unchecked // 0;
    exit(@missing ? 1 : 0);
' "$DOC"
status=$?

echo "secret-like lines (must be placeholders or config path names, never values):"
grep -nE -i '(api[_-]?key|secret|passw(or)?d|token|bearer)[^|`]*[:=][[:space:]]*["'"'"']?[A-Za-z0-9+/_\-]{16,}|-----BEGIN [A-Z ]*PRIVATE KEY|AIza[0-9A-Za-z_\-]{35}|\bsk-[A-Za-z0-9]{20,}|"private_key"' "$DOC" || echo "(none)"
exit $status
