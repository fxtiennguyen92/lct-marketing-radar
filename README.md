# lct-marketing-radar

Chương trình chạy trên PC (hoặc VPS) để **thu thập trend**, **xử lý bằng AI** và **đẩy kết quả lên lct-marketing**
(module Radar). Radar không có giao diện riêng: mọi thứ nó làm đều xem được ở **lct-marketing → Radar** (chỉ quản trị viên).

```
PC / VPS (repo này)                                   Web lct-marketing (Laravel)
┌──────────────────────────────────┐   HTTPS + HMAC   ┌──────────────────────────────┐
│ collectors  → kho thô SQLite      │ ───────────────▶ │ /radar-api: lưu dữ liệu thô, │
│ pipeline    → trend, điểm, AI     │                  │ trend, điểm, ý tưởng, kế hoạch│
│ daemon      → lịch + nhận lệnh    │ ◀─────────────── │ admin bấm "Chạy radar ngay"   │
└──────────────────────────────────┘  (radar tự hỏi)  └──────────────────────────────┘
```

PC luôn là bên gọi lên web, nên **không cần mở cổng** nào trên PC.

## Nguồn dữ liệu

| Nguồn | Cách lấy | Cần IP Việt Nam | Mặc định |
|---|---|---|---|
| TikTok Creative Center (hashtag, nhạc, creator, video, Top Ads, Keyword Insights) | Playwright, bắt JSON nội bộ của trang | Không (chọn quốc gia VN) | Bật |
| Facebook Ad Library (từ khoá ngách, trang đối thủ) | Playwright, bắt GraphQL của trang | Không (chọn quốc gia VN) | Bật |
| Google Trends (mức quan tâm, truy vấn tăng mạnh/hàng đầu, theo tỉnh) | Endpoint của trends.google.com | Không (`geo=VN`) | Bật |
| YouTube (thịnh hành, video theo từ khoá) | YouTube Data API v3 chính thức | Không (`regionCode=VN`) | Bật khi có `YOUTUBE_API_KEY` |
| Gợi ý tìm kiếm Google, YouTube | suggestqueries | Không (`hl=vi`, `gl=vn`) | Bật |
| Báo chí | RSS | Không | Bật |
| Số liệu hashtag ngách tiktok.com | Playwright | **Có** | Tắt |
| Gợi ý tìm kiếm Shopee | Playwright | **Có** | Tắt |

Từ khoá, hashtag, RSS, trang đối thủ… **không cấu hình ở đây** mà ở web (Radar → Cấu hình), theo 3 tầng:
hệ thống → ngành → công ty. Radar tải cấu hình đó mỗi lần chạy.

## Cài đặt (Windows, macOS, Linux)

Cần Python 3.10 trở lên.

```bash
git clone https://github.com/fxtiennguyen92/lct-marketing-radar.git
cd lct-marketing-radar
python -m venv .venv
# Windows: .venv\Scripts\activate      macOS/Linux: source .venv/bin/activate
pip install -e .
playwright install chromium

# Tuỳ chọn: embedding chạy ngay trên máy, hiểu tiếng Việt (tải mô hình ~500 MB lần đầu)
pip install -e ".[local-embeddings]"

cp .env.example .env              # Windows: copy .env.example .env
cp config.example.yaml config.yaml
```

Sửa `.env`:

- `RADAR_WEB_URL`: địa chỉ web (local: `http://localhost:8000`)
- `RADAR_SECRET`: **giống hệt** `RADAR_SECRET` trong `.env` của web. Tạo một chuỗi ngẫu nhiên:
  `php -r "echo bin2hex(random_bytes(32));"` rồi dán vào cả hai nơi.
- `ANTHROPIC_API_KEY`: để chấm điểm AI, tạo ý tưởng, lập kế hoạch. Không có thì radar vẫn thu thập và chấm điểm bằng luật + độ tương đồng.
- `YOUTUBE_API_KEY` (tuỳ chọn)

Kiểm tra:

```bash
radar check
```

## Chạy

```bash
radar run                         # chạy toàn bộ một lần: thu thập → xử lý → AI
radar run --mode collect          # chỉ thu thập
radar collect google_trends       # chỉ một nguồn (creative_center, ad_library, youtube, autocomplete, news…)
radar run --mode pipeline         # chỉ xử lý + chấm điểm + ý tưởng (dùng dữ liệu đã thu)
radar run --mode plans --force    # lập lại kế hoạch tháng
radar run --dry-run               # chạy thử, không gửi lên web (ghi JSON ra data/dry-run/)

radar daemon                      # chạy nền: theo lịch (config.yaml → schedule) + nhận lệnh từ web
radar listen                      # chỉ nhận lệnh từ web
radar flush                       # gửi nốt dữ liệu còn tồn (khi lần trước mất mạng)
radar discover creative-center    # mở trình duyệt, ghi lại các URL API mà trang gọi
```

### Để radar tự chạy khi bật máy

- **Windows**: Task Scheduler → Create Task → Trigger "At log on" → Action:
  `C:\đường-dẫn\lct-marketing-radar\.venv\Scripts\radar.exe daemon`, "Start in": thư mục repo.
- **macOS**: tạo LaunchAgent chạy `.venv/bin/radar daemon` với WorkingDirectory là thư mục repo.
- **Linux/VPS**: systemd service `ExecStart=/đường-dẫn/.venv/bin/radar daemon`.

Máy tắt lúc tới giờ thì khi bật lại radar chạy bù một lần. Quá `RADAR_STALE_AFTER_HOURS` (mặc định 30 giờ)
không có lần chạy thành công, web hiện cảnh báo ở Radar → Tổng quan và gửi mail tới `RADAR_ALERT_EMAIL`.

### Thử ở máy local cùng web

```bash
# Terminal 1-2 (repo lct-marketing): php artisan serve  +  php artisan queue:work
# .env của web: RADAR_SECRET=chuoi-bi-mat
# .env của radar: RADAR_WEB_URL=http://localhost:8000, RADAR_SECRET=chuoi-bi-mat
radar check
python scripts/demo_data.py       # đẩy DỮ LIỆU MẪU để xem giao diện (chỉ dùng ở local)
radar run                         # chạy thật
```

Trên web: Radar → Cấu hình → bật Radar cho một công ty và điền hồ sơ, chọn ngành
(`php artisan db:seed --class="App\Modules\Radar\Database\RadarSeeder"` tạo sẵn 3 ngành mẫu).

## Xử lý

1. **Chuẩn hoá** (`radar/pipeline/normalize.py`): gom dữ liệu thô thành trend, gộp biến thể tiếng Việt
   (`#DưỡngDa` = `#duongda`), gộp tín hiệu nhiều nguồn (Google tăng mạnh + gợi ý tìm kiếm mới).
2. **Tốc độ tăng, giai đoạn, hạn đăng** (`velocity.py`): tính bằng code, không dùng AI.
3. **Gom chủ đề** (`embeddings.py`): theo độ tương đồng embedding trong từng ngành.
4. **Chấm điểm** (`scoring.py`): luật → độ tương đồng với hồ sơ doanh nghiệp → AI chấm top N mỗi công ty.
   Phản hồi "dùng / bỏ qua / không liên quan" của khách trên web được dùng ở lần chạy sau.
5. **Ý tưởng** (`ideas.py`): mô hình viết tạo góc triển khai, kịch bản, caption, hashtag cho trend điểm cao.
6. **Kế hoạch tháng** (`plans.py`): từ ngày 25, lập kế hoạch tháng sau: khung cố định (mùa vụ, trụ cột) + ô trend.

Mọi lời gọi AI (prompt, kết quả, token, chi phí) xem ở web: Radar → Nhật ký AI. Khai báo giá model trong
`config.yaml` (`ai.prices`) để có cột chi phí.

## Dữ liệu trên máy

`data/radar.db` (SQLite) giữ **toàn bộ dữ liệu thô** (web chỉ giữ 90 ngày), hàng đợi gửi lên web, cache embedding.
Đây là tài sản dữ liệu lịch sử: nên sao lưu định kỳ. Muốn tự khám phá dữ liệu:

```bash
pip install datasette
datasette data/radar.db
```

## Khi một nguồn ngừng hoạt động

Các trang như Creative Center, Ad Library đổi cấu trúc thường xuyên. Collector đọc JSON theo khoá nhận diện
(không theo vị trí) nên chịu được thay đổi nhỏ. Khi một nguồn trả 0 bản ghi:

1. Xem Radar → Lần chạy → bước `collect:<nguồn>` → "chi tiết": lỗi và các URL API đã thấy.
2. Chạy `radar discover creative-center` (hoặc `ad-library`, `tiktok`): mở trình duyệt, ghi các URL API vào
   `data/discover-*.json`. Gửi file này cho dev để sửa collector.

## Phát triển

```bash
pip install -e ".[dev]"
pytest
```

Chữ ký HMAC dùng chung một bộ giá trị mẫu với test của lct-marketing (`tests/test_signature_and_text.py`
và `tests/Feature/Radar/RadarApiTest.php`): đổi cách ký ở một bên thì test bên kia báo lỗi.
