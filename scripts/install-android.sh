#!/usr/bin/env bash
# Build and install the debug APK on an ADB-connected Android device.
#
# Usage:
#   ./scripts/install-android.sh                # debug update install (preserves app data / login)
#   ./scripts/install-android.sh --clean        # uninstall first, then fresh install
#   ./scripts/install-android.sh --skip-build   # install existing APK without rebuilding
#
# Environment variables:
#   ADB_SERIAL  Pin a specific device serial (required when multiple adb devices
#               are attached, e.g. the Docker emulator + a physical phone).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
FRONTEND_DIR="$PROJECT_ROOT/frontend"
ANDROID_DIR="$FRONTEND_DIR/android"
APK_PATH="$ANDROID_DIR/app/build/outputs/apk/debug/app-debug.apk"
PACKAGE="cn.cablab.community"
ADB="${ADB:-${ANDROID_HOME:+$ANDROID_HOME/platform-tools/adb}}"
ADB="${ADB:-adb}"

# Optional device pin; adb_dev() wraps every device-facing adb call with -s.
ADB_SERIAL="${ADB_SERIAL:-}"
adb_dev() {
  if [[ -n "$ADB_SERIAL" ]]; then
    "$ADB" -s "$ADB_SERIAL" "$@"
  else
    "$ADB" "$@"
  fi
}

CLEAN=false
SKIP_BUILD=false

for arg in "$@"; do
  case "$arg" in
    --clean)    CLEAN=true ;;
    --skip-build) SKIP_BUILD=true ;;
    -h|--help)
      echo "用法  $0 [--clean] [--skip-build]"
      echo "默认构建并覆盖安装 debug APK，保留设备上的应用数据。"
      echo "  --clean           先卸载再安装，会清除登录状态和所有应用数据"
      echo "  --skip-build      直接安装已构建的 debug APK"
      exit 0
      ;;
    *)
      echo "不支持的参数 $arg" >&2
      exit 1
      ;;
  esac
done

# Pin the selected device for the whole build and install.
if [[ "$(adb_dev get-state)" != "device" ]]; then
  echo "请连接可用的 Android 设备。多台设备同时在线时，请用 ADB_SERIAL 指定目标设备。" >&2
  exit 1
fi
ADB_SERIAL="$(adb_dev get-serialno)"
echo "📱 安装设备 $ADB_SERIAL"

# Build
if ! $SKIP_BUILD; then
  echo "🔨 构建学习端"
  cd "$FRONTEND_DIR"
  npm run build

  echo "🔄 同步 Android 资源"
  npx cap sync android

  echo "📦 构建 debug APK"
  cd "$ANDROID_DIR"
  ./gradlew :app:assembleDebug --quiet
fi

if [[ ! -f "$APK_PATH" ]]; then
  echo "未找到 $APK_PATH，请先运行 $0 构建调试包。" >&2
  exit 1
fi

# Clean install if requested, once the replacement APK is ready.
if $CLEAN && [[ -n "$(adb_dev shell pm path "$PACKAGE")" ]]; then
  echo "🗑  卸载 $PACKAGE"
  adb_dev uninstall "$PACKAGE"
fi

APK_SIZE=$(du -h "$APK_PATH" | awk '{print $1}')
echo "📲 安装 debug APK（$APK_SIZE）"
adb_dev install -r "$APK_PATH"

echo "✅ debug APK 已安装"
