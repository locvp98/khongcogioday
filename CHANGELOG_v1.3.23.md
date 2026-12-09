# v1.3.23 — Gửi prompt vào Chrome Muse từ điện thoại

- Thêm nút **Gửi prompt** cho từng tab trên giao diện điều khiển điện thoại. Khung nhập có hai nút **Gửi** và **Thoát**.
- Nội dung được chuyển qua máy chủ PC tới đúng Chrome Muse của tài khoản đang chọn. PC xác nhận ô nhập và nút gửi theo selector đã cấu hình, rồi trả kết quả về điện thoại.
- Chặn gửi khi tab/tài khoản đang chạy luồng video để tránh trộn prompt thủ công vào tiến trình tự động.
- Thêm `margin-top: 16px` cho hàng nút thao tác trong mỗi tab trên điện thoại.
- Giao diện được PC phục vụ trực tiếp nên APK đã cài không cần build/cài lại.
