# Muse Video Parallel Studio v1.2 — Tải MP4 từ menu và RESET riêng từng tab

## 1. Sửa trường hợp Muse đã trả video nhưng app vẫn chờ

- Ưu tiên kết quả MP4 nằm trong phản hồi mới gắn với prompt của đúng Chrome.
- Nếu có thẻ phát video nhưng không có liên kết MP4 rõ ràng, ứng dụng thử mở **dấu ba chấm (More)** của chính phản hồi/video mới và chọn **Download** trong menu vừa mở; nhận file bằng sự kiện tải xuống của Playwright, xác minh container MP4 trước khi ghi vào thư mục đầu ra.
- Nếu nguồn `blob:` hoặc URL MP4 tải lỗi, chương trình thử tải bằng menu của chính video mới thay vì chỉ báo lỗi.
- Có cơ chế dự phòng cho giao diện không chứa thuộc tính `data-message-item`: đánh dấu các video cũ trước khi gửi prompt, chỉ cân nhắc đúng **một thẻ video mới**, và chỉ click menu nằm trong phần tử bao quanh thẻ đó. Nếu có nhiều kết quả hoặc không tìm được menu gắn với thẻ, báo lỗi — tuyệt đối không click nút Download toàn trang.
- Hiển thị trạng thái: phát hiện video → mở menu → Chrome tải → xác minh MP4 → trích frame. Nếu vẫn không xác định được đúng MP4, ứng dụng không tự gán video cũ.

## 2. Nút RESET riêng bên trong mỗi tab TXT

- Nút màu cam **RESET TAB · KIỂM TRA FRAME & TẠO LẠI CẢNH ĐANG KẸT** nằm dưới tên TXT, có hộp thoại xác nhận (mặc định Không).
- Khi tab đang tạo video, nút RESET gửi cờ ngắt an toàn tới tác vụ chờ/tải của đúng Chrome, chờ hành động cũ thực sự kết thúc, rồi ưu tiên khởi động lại tab đó.
- Video đã lưu hợp lệ và có checksum không bị ghi đè hoặc tạo lại.
- Trước cảnh còn thiếu, kiểm tra `video/<TXT>/<N>.mp4` đã hoàn thành, khớp hash; kiểm tra ảnh frame cuối và tệp `.provenance.json` (hash nguồn MP4 + hash ảnh). Nếu thiếu/không khớp, trích lại từ chính MP4 đó.
- Sau RESET phải mở **hội thoại Muse mới và kiểm tra không khôi phục hội thoại cũ** trước khi gửi prompt. Mục đích: tránh kết quả cũ đến muộn bị gán cho cảnh tạo lại.
- Nếu chưa có Chrome rảnh, yêu cầu RESET được xếp chờ ưu tiên trên tab đó; các tab khác vẫn xử lý độc lập.
- Nếu không thể mở hội thoại trống / đăng nhập Muse hết hạn / file MP4 hỏng, dừng an toàn và báo lỗi; KHÔNG giả vờ đã reset thành công.

## 3. Cài đặt và tương thích

- Giữ nguyên môi trường thư viện cài đặt chung `%LOCALAPPDATA%\MuseMediaSharedRuntime\venv` và dữ liệu riêng `%LOCALAPPDATA%\MuseVideoParallelStudio`.
- Không chia sẻ profile/cookie với ứng dụng tạo ảnh cũ.
- Không thay đổi đường dẫn dự án, thứ tự `001.mp4`, `002.mp4` hoặc dữ liệu TXT/MP4 đã lưu.
- 1 file TXT = 1 tab = 1 Chrome đang chạy, nhiều tab được phép chạy song song.

## 4. Giới hạn quan trọng

Đã kiểm tra trên mã nguồn và bộ mô phỏng, **chưa xác minh trực tiếp trên tài khoản Muse thật**. Cấu trúc HTML, nút menu và luồng tải Muse có thể thay đổi. Nếu video đã tạo trên Muse mà chưa được ứng dụng xác minh và lưu, nhấn RESET có thể khiến Muse tạo lại video đó và tiêu tốn hạn mức. Không có cơ chế nào đảm bảo Muse ngừng sinh video ở máy chủ sau khi người dùng reset.
