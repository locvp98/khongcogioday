# v1.3 – Chẩn đoán lỗi, Reset, xác minh thời lượng video

## Log lỗi tự động
- Tạo nhật ký cho mỗi lần mở ứng dụng trong `%LOCALAPPDATA%\MuseVideoParallelStudio\logs\`.
- `session_*.log`: dòng thời gian và các giai đoạn đang chạy, thời gian, tab, tài khoản, job.
- `errors_*.log`: chi tiết lỗi, traceback, bước tải MP4/khôi phục frame/reset bị lỗi.
- Nút **XUẤT LOG LỖI** ở tab **THƯ MỤC & CÁC TAB VIDEO** và **CÀI ĐẶT CHUNG** xuất báo cáo TXT dễ gửi.
- Nút **MỞ THƯ MỤC LOG** trong **CÀI ĐẶT CHUNG**.
- Nếu app đứng chờ nhưng chưa báo lỗi, vẫn bấm XUẤT LOG LỖI để ghi nhận trạng thái và bước đang chạy.
- Báo cáo không tự đính kèm cookie, mật khẩu, profile Chrome hay toàn bộ prompt; token và đường dẫn web được che. Vẫn phải tự kiểm tra file trước khi chia sẻ.

## Sửa điều phối và chọn bản video cuối
- Khi bấm RESET trong thời gian cooldown, app yêu cầu hủy chờ và ưu tiên chạy lại tab được reset; không cần đợi hết 300 giây.
- RESET yêu cầu hội thoại mới trước khi gửi lại prompt; nếu không mở được sẽ ghi rõ lỗi trong log.
- Khi Muse có nhiều phiên bản video của cùng một scene, app đợi phiên bản cuối ổn định và kiểm tra độ dài trước khi lưu. Nếu MP4 dài hơn số giây yêu cầu có thể cắt; nếu ngắn hơn sẽ báo lỗi, không nối frame sai.
- Vẫn giữ video đã lưu và frame được xác minh; mỗi tab có một Chrome độc lập.

## Giới hạn kiểm thử
- Bộ kiểm thử Python và trình duyệt mô phỏng không thay thế chạy thực tế trên tài khoản Muse.
- Định dạng trình phát hoặc các nút tải của Muse có thể thay đổi; khi lỗi hãy xuất báo cáo TXT để phân tích theo đúng trạng thái hiện tại.
