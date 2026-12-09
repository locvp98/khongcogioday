# v1.3.6 — Cứu tải MP4 khi Muse đã trả video

- Sửa trường hợp Muse **thay nguồn phát của thẻ video đang có**, không thêm thẻ mới. App so sánh nguồn phát với dữ liệu **trước khi gửi prompt** thay vì đòi tăng số thẻ video; không nhận nhầm video cũ khi Muse dựng lại DOM với cùng nguồn.
- Bổ sung nhận diện link MP4 Muse xuất hiện mới ở khu vực khác của trang khi giao diện Muse không dùng thuộc tính assistant-message dự kiến.
- Nếu Muse đã hiện video nhưng nút tải chưa sẵn sàng, **thử tải lại tối đa 3 lần trong cùng cuộc trò chuyện**. Mỗi lần đối chiếu lại kết quả cuối; không gửi prompt thêm lần nào.
- Vẫn ưu tiên video ở phản hồi mới nhất của prompt và bản đã cắt/kiểm tra thời lượng. MP4 đã xác minh và frame nối cảnh từ các job đã hoàn thành vẫn được giữ nguyên.
- Khi không thể phân biệt video cuối/MP4 không tải được, ghi log và `video/ten_tab/can_kiem_tra/video_XXX/debug_video.json` rồi dừng để xác nhận. Không tự lấy video cũ hoặc lặp prompt vô hạn.
- Không cần New Chat, không thay đổi hồ sơ Chrome, nguồn TXT hay thư mục lưu. Runtime cài đặt vẫn dùng chung với các bản 1.3.x.

**Kiểm thử**: Chromium mô phỏng; chưa thể bảo đảm tương thích 100% với giao diện Muse thực trên máy người dùng. Khi treo hãy dùng Xuất log lỗi và gửi `debug_video.json`, không cần gửi mật khẩu/cookie.
