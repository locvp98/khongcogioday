# v1.3.39

- Cache thống kê hàng đợi theo metadata của các file trạng thái, tránh phân tích lại JSON không đổi trong mỗi vòng UI.
- Giới hạn dựng lại thư viện video khi tab đang chạy còn tối đa một lần mỗi 4,5 giây.
- Bỏ cập nhật lại các nút tab TXT khi tên và tab được chọn không đổi.
- Thêm API IP dự phòng khi dịch vụ kiểm tra VPN chính lỗi DNS; vẫn chặn chạy nếu chưa xác minh được quốc gia.
