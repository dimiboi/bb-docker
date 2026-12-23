#!/bin/sh
set -eu

PROFILE_NAME=bb-box-nested-v1

check_profile() {
    [ -r /aa/profiles ] || return 1
    awk -v name="$PROFILE_NAME" '
        $1 == name && $2 == "(enforce)" { found = 1 }
        $1 == name && $2 != "(enforce)" { other = 1 }
        END { if (other) exit 2; if (!found) exit 1 }
    ' /aa/profiles
}

case "${1:-run}" in
    check)
        check_profile
        ;;
    run)
        if check_profile; then
            exec sleep infinity
        else
            status=$?
            [ "$status" -eq 1 ] || {
                echo "profile $PROFILE_NAME exists but is not in enforce mode" >&2
                exit 1
            }
        fi
        [ -w /aa/.load ] || { echo "/aa/.load is not writable" >&2; exit 1; }
        apparmor_parser -K -f /aa -a /policy
        check_profile || { echo "profile $PROFILE_NAME did not become enforce-ready" >&2; exit 1; }
        exec sleep infinity
        ;;
    *)
        echo "usage: $0 [run|check]" >&2
        exit 2
        ;;
esac
