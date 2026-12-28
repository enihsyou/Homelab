#!/bin/sh
set -eu
sed '$d' /etc/qmd/markdown.stignore
# Register existing parent directories too, otherwise peers report them as pending.
# Deny other children before allowing the directory. Never interpolate glob syntax.
find . -depth -mindepth 1 -type d -print0 | while IFS= read -r -d '' dir; do
  case "$dir" in
    */.*|*'['*|*']'*|*'?'*|*'*'*|*'{'*|*'}'*|*'\'*|*[[:cntrl:]]*) continue ;;
  esac
  printf '%s/*\n!%s\n' "${dir#.}" "${dir#.}"
done
echo '*'
