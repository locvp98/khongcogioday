# v1.3.34

- Sau khi chạy xong mỗi tab, quét lại trạng thái MP4 theo số prompt và xác minh MP4.
- Tự chạy lại đúng các cảnh còn thiếu/lỗi thêm một lượt; giữ nguyên các video đã hợp lệ.
- Ghi `batch_result.json`, `_failed.json` và `_failed.csv` sau lượt quét cuối để lưu số lượng hoàn tất và lỗi còn lại.
- Nối cảnh tiếp tục từ cảnh thiếu đầu tiên và frame cuối MP4 hợp lệ gần nhất.
