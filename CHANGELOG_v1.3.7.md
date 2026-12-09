# Muse Video Parallel Studio v1.3.7 — Dropdown tài khoản từng tab + Pause NGẮT NGAY

- Thêm dropdown trong mỗi tab TXT, mặc định chưa chọn tài khoản. Dropdown chỉ hiện những tài khoản đã bật, chưa mở Chrome và chưa có tab khác giữ; kiểm tra trùng ngay khi chọn và lần nữa trước khi chạy.
- Bắt buộc chọn thủ công tài khoản cho từng TXT. Chỉ một tác vụ video trên một tài khoản Chrome. Mỗi tab và profile Chrome độc lập.
- Đặt nút ⏸ PAUSE cạnh dropdown. Nhấn PAUSE **ngắt ngay** luồng chờ/render tự động trong ứng dụng; không đợi cảnh đang tạo xong. Không đóng, xóa hoặc reset Chrome cũ.
- Khi worker kết thúc ngắt, ô tài khoản trả về trống để người dùng chọn tài khoản khác chưa mở. Cùng nút trở thành ▶ TIẾP TỤC.
- Tiếp tục ở Chrome mới từ cảnh chưa hoàn thành, trích frame cuối từ MP4 đã hoàn tất và được lưu hợp lệ gần nhất; nếu không có MP4 trước đó thì tạo từ cảnh 1 không có frame. Hỗ trợ chuyển tiếp cả từ các video trước đó tạo ở chế độ độc lập, lưu dấu chuyển chế độ trong jobs.json.
- Giữ nguyên MP4/metadata cảnh đã ghi nhận hoàn thành. MP4 chưa xác minh trong lúc ngắt không tự được tính là hoàn thành; có thể cần kiểm tra/gán thủ công để tránh lặp video Muse phía máy chủ.
- Thêm bài kiểm thử riêng về ngắt bất đồng bộ không chờ video, bộ chọn độc quyền và chuyển frame khi đổi tài khoản.

**Lưu ý kỹ thuật:** PAUSE ngắt tác vụ tại ứng dụng; không hủy video đã gửi sang máy chủ Muse. Bản này được kiểm thử cục bộ bằng mô phỏng, chưa kiểm chứng UI Muse thực tế trên Windows.
