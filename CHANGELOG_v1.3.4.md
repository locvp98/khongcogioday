# v1.3.4 — Sửa Resume bị chặn do New Chat

- Bắt nguồn từ errors_20261110_180957_598638.log và session_20261110_180957_598638.log.
- Không coi video sidebar là video hội thoại hiện hành.
- Thử selector được chọn, rồi đến nút New Chat có nhãn rõ; bắt buộc xác minh chat đã trống.
- Có thể dùng chat mới do người dùng tự mở trong chính Chrome đó, không mở thêm một tab vô tình vào lịch sử cũ.
- Chờ kiểm tra lại sau khi UI hydrate; dừng an toàn nếu video cũ vẫn thuộc khung chat.
- Không xóa profile hay MP4 cũ, không khởi động lại chuỗi từ đầu.
