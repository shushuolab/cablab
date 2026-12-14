#!/usr/bin/env sh
# 每个实例使用独立密钥。已有配置由实例管理员维护。
set -eu
cd "$(dirname "$0")/.."
if [ -e .env ]; then
    echo "已保留现有 .env"
    exit 0
fi
umask 077
temp=$(mktemp .env.XXXXXX)
trap 'rm -f "$temp"' EXIT
secret() { od -An -N32 -tx1 /dev/urandom | tr -d ' \n'; }
while IFS= read -r line; do
    case "$line" in
        POSTGRES_PASSWORD=|SECRET_KEY=) printf '%s%s\n' "$line" "$(secret)" ;;
        *) printf '%s\n' "$line" ;;
    esac
done < .env.example > "$temp"
ln "$temp" .env
echo "已创建 .env"
