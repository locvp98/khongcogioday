# v1.3.22 — Tự kết nối điện thoại

- PC tự bật máy chủ điều khiển khi khởi chạy, luôn dùng cổng LAN 8765.
- Mã ghép nối được lưu trong `%LOCALAPPDATA%\MuseVideoParallelStudio\mobile_pairing.json` và giữ ổn định qua các lần mở PC.
- APK v1.1 lưu liên kết PC sau lần ghép nối đầu tiên, tự mở lại liên kết đó và thử kết nối lại khi PC chưa sẵn sàng.
- Nếu IP nội bộ PC đổi, ghép nối lại APK bằng liên kết mới; dữ liệu cũ vẫn có thể dùng cho đến khi IP thay đổi.
