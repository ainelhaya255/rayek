#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail

echo "=== تجهيز رايق (Rayek) على أندرويد (Termux) ==="
pkg update -y
pkg install -y python git

pip install --upgrade pip
pip install -r requirements.txt

echo ""
echo "تم التجهيز بنجاح!"
echo "لتشغيل الوكيل:"
echo "  bash start.sh"
echo "ثم افتح في متصفح الموبايل:"
echo "  http://127.0.0.1:8080"
echo "واضغط قائمة المتصفح -> إضافة إلى الشاشة الرئيسية (Install App)."
