# Muse Video Parallel Studio v1.3.3 — Sửa TIẾP TỤC và nhận diện kết quả Muse

## Sửa theo lỗi thực tế

- Khi nhấn **TIẾP TỤC** ở giữa chuỗi (ví dụ 56/143), ứng dụng luôn chuẩn bị một trang chat Muse mới và **xác minh không còn video cũ** trước khi gửi prompt #057. Việc Muse dựng lại hàng chục thẻ cũ không được phép khiến chúng trở thành kết quả mới của #057.
- Nếu không nhận diện được nút **New Chat** hoặc Muse vẫn khôi phục lịch sử cũ, ứng dụng **dừng và báo cần cấu hình** thay vì tự ghép video sai. Vào **CÀI ĐẶT CHUNG → Nút New Chat (RESET) → Chọn trên trang** một lần.
- Khi một phản hồi mới chứa nhiều liên kết video (bản nháp, bản sau khi cắt), ứng dụng **đợi thêm phản hồi cuối** thay vì kết luận lỗi ngay. Nếu vẫn không rõ sau khoảng thời gian ổn định, dừng để người dùng đối chiếu.
- Mỗi tab có nút **GÁN MP4 ĐÃ TẢI · ĐÚNG CẢNH**. Bạn tự chọn MP4 và xác nhận prompt tương ứng, ứng dụng kiểm tra container, thời lượng, checksum; không ghi đè cảnh đã hoàn thành. Sau đó nhấn **TIẾP TỤC** để lấy frame cuối và tạo cảnh kế tiếp.
- Dữ liệu ứng dụng/video và Chrome profile được giữ nguyên ở vị trí v1.3.1. Không chia sẻ cache với ứng dụng tạo ảnh.

## Quy trình cứu khi Muse đã tạo video nhưng app không tải

1. **Dừng tab** rồi tải đúng MP4 cuối cùng từ Muse nếu đã tạo.
2. Mở tab tương ứng, chọn **GÁN MP4 ĐÃ TẢI · ĐÚNG CẢNH**. Số cảnh mặc định là cảnh đầu tiên chưa hoàn thành; **không được bỏ qua cảnh** trong chuỗi nối frame.
3. Xác nhận đúng prompt/video bằng tay. Ứng dụng lưu `video/<TXT>/<số>.mp4` và cập nhật `jobs.json`.
4. Nhấn **↻ TIẾP TỤC + KIỂM TRA FRAME CUỐI**. App dùng lại MP4 đã lưu, phục hồi frame thiếu, mở chat mới an toàn và tiếp tục cảnh sau.
5. Nếu báo thiếu nút New Chat: vào **CÀI ĐẶT CHUNG → Nút New Chat (RESET) → Chọn trên trang** để chọn chính xác nút trên Muse. Không tự chọn nút `Chats` chung.

**Giới hạn:** Chưa được thử trên phiên Muse thật của người dùng. Bài kiểm thử trình duyệt là trang mô phỏng. Nếu Muse thay đổi HTML hoặc các clip chưa thể phân biệt, chương trình vẫn dừng để xác minh, không tự chọn một video cũ.
