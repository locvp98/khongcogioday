# v1.3.8 — Kiểm tra hoàn chỉnh trước khi lưu MP4 (11/11/2026)

Nền tảng: v1.3.7, giữ nguyên cơ chế chọn 1 TK/tab, chống trùng TK, Pause tức thì, lấy frame cuối từ MP4 đã lưu, resume/RESET và quét TXT.

## Sửa lỗi

1. Thêm engine/mp4_integrity.py. `inspect_mp4_boxes`: duyệt atom cấp cao (bao gồm extended size) và phát hiện box bị cắt, yêu cầu ftyp + moov + mdat. `verify_downloaded_mp4`: FFmpeg thử giải mã frame cuối; dùng cho mọi luồng tải tự động và MP4 được gán thủ công.
2. `commit_verified_mp4`: tạo output chỉ sau khi xác minh, dùng hardlink/rename không thay thế; nếu output đã tồn tại (dù lỗi) sẽ không ghi đè.
3. `VideoMixin`: chuẩn hóa chốt lưu file cho Chrome Download, URL Muse và `blob:`. Tất cả tải vào .incomplete trước, kiểm tra và xóa file tạm khi lỗi. URL/Blob dùng await có ngắt Pause, kiểm tra Content-Length và giới hạn 800 MB. Phản hồi API được dispose sau khi dùng.
4. Chống commit muộn khi Pause: kiểm tra cờ dừng cả trước và sau kiểm tra FFmpeg trong luồng nền.
5. Tránh listener lưu một bản sao nữa của video tự động trong `tai_thu_cong`; tải chủ động bằng Chrome vẫn được bảo quản độc lập, kiểm tra MP4 và chống trùng tên mà không ghi đè.
6. `engine/browser.py`: ở worker chạy video song song, nhận diện chính xác `Đã gửi prompt VIDEO...` để xử lý kết quả chưa rõ như job đã gửi; không tự resubmit khi render/tải gặp sự cố sau bước Send.
7. `JobJournal.approve_video`: kiểm tra MP4 thực trước khi gán; giữ nguyên file nguồn và từ chối ghi đè đầu ra.

## Phạm vi và giới hạn

- **Không thay đổi** định dạng jobs.json, thư mục lưu video, trình quản lý tài khoản, số cảnh, logic Pause hoặc quy tắc gửi prompt.
- FFmpeg bắt buộc để xác minh video mới. Nếu chưa có, ứng dụng báo lỗi và **không đánh dấu video hỏng là hoàn thành**.
- Tải URL trực tiếp từ Playwright vẫn có giới hạn bộ nhớ khi HTTP response được buffer; áp giới hạn 800 MB, có kiểm tra Pause và hướng dẫn tải thủ công khi vượt ngưỡng.
- Không có thử nghiệm tích hợp trên Muse thực tế và Windows GUI.
