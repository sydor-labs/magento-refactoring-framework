# Arguments: project root, module folder, Vendor/Module, PHP binary, Composer packages the module requires.
# Exit code 0: compiled; 1: compilation failed; 3: the temporary Magento could not be prepared.
project=$1 module=$2 name=$3 php=$4
shift 4
packages=$*
root=$(mktemp -d) && [ -n "$root" ] || exit 3
trap 'rm -rf "$root"' EXIT
trap 'exit 3' HUP INT TERM
export XDEBUG_MODE=off

prepare() {
    set -e
    cd "$project"
    mkdir -p "$root/app/code/$name" "$root/app/etc" "$root/vendor" "$root/generated" "$root/var" "$root/bin"
    for file in di.xml vendor_path.php registration_globlist.php NonComposerComponentRegistration.php; do
        cp "app/etc/$file" "$root/app/etc/"
    done
    cp app/autoload.php app/bootstrap.php "$root/app/"
    cp bin/magento "$root/bin/"
    cp composer.json "$root/"
    if [ -f composer.lock ]; then cp composer.lock "$root/"; fi
    # Links are followed: the copies are edited below and must never lead back to the project.
    # A package of laminas looks for vendor/autoload.php next to its own real folder.
    for item in vendor/*; do
        case "$item" in
            vendor/composer|vendor/autoload.php|vendor/laminas) cp -rL "$item" "$root/vendor/" ;;
            *) ln -s "$project/$item" "$root/vendor/" ;;
        esac
    done
    # An optimized class map would point to generated and custom classes that are not in the temporary copy.
    sed -i "/=> .*'\/\(generated\|app\)\/code\/.*\.php',/d" \
        "$root/vendor/composer/autoload_static.php" "$root/vendor/composer/autoload_classmap.php"
    cp -rL setup lib "$root/"
    find "$root/setup" -depth -type d -name Test -exec rm -rf {} +
    cp -rL "$module/." "$root/app/code/$name/"
    cd "$root"
    "$php" -d memory_limit=-1 bin/magento module:enable --all >"$root/enable" || { tail -c 1500 "$root/enable"; return 1; }
    PACKAGES=$packages "$php" -r '
        require "app/bootstrap.php";
        $registrar = new Magento\Framework\Component\ComponentRegistrar();
        $modules = (include "app/etc/config.php")["modules"];
        $allowed = array_merge(["/vendor/magento/"], array_map(
            function ($package) { return "/vendor/$package/"; }, array_filter(explode(" ", getenv("PACKAGES")))));
        foreach (array_keys($modules) as $name) {
            $path = $registrar->getPath("module", $name) . "/";
            $isAllowed = strpos($path, getcwd() . "/app/code/") === 0;
            foreach ($allowed as $part) {
                $isAllowed = $isAllowed || strpos($path, $part) !== false;
            }
            $modules[$name] = (int)$isAllowed;
        }
        file_put_contents("app/etc/config.php", "<?php return " . var_export(["modules" => $modules], true) . ";");
        $target = str_replace("/", "_", $argv[1]);
        if (empty($modules[$target])) {
            fwrite(STDERR, "$target is not registered");
            exit(1);
        }
        echo array_sum($modules), " modules enabled, ", count($modules) - array_sum($modules), " disabled\n";
    ' "$name"
}

(prepare)
[ $? -eq 0 ] || exit 3
cd "$root" && "$php" -d memory_limit=-1 bin/magento setup:di:compile --no-ansi >"$root/result" 2>&1
if grep -q "dependency injection configuration successfully" "$root/result"; then exit 0; fi
tail -c 3000 "$root/result"
exit 1
