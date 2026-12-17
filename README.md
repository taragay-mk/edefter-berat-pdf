# edefter-berat-pdf (`berat2pdf`)

GİB e-Defter Berat `.xml` ve (iç içe) `.zip` dosyalarından Java/JVM, `wkhtmltopdf` ve `saxonche` bağımlılığı OLMADAN **lxml + Playwright + openpyxl** yığınıyla PDF ve Excel raporu üreten modern Python CLI aracı.

## Özellikler
- **Sıfır Java / `saxonche`, tam GİB XSLT uyumu:** GİB'in `berat.xslt` dosyasındaki XSLT 2.0 başlık (`version="2.0"`, `<xsl:character-map>`, `use-character-maps`) kalıntılarını bellekte otomatik olarak XSLT 1.0'a normalize edip `lxml.etree.XSLT` ile 1 kez derler; dönüşüm sonrası `128..159` kontrol karakterlerini temizler.
- **Otomatik XSLT keşfi:** `--xsl` verilmezse sırasıyla taranan ZIP arşivi içindeki `berat.xslt` ve çalışma dizinindeki `./berat.xslt` otomatik kullanılır.
- **Tek tarayıcı oturumu, diske HTML yok:** Playwright Chromium oturumu toplu işlemde 1 kez açılır; HTML `page.set_content()` üzerinden doğrudan bellekten PDF'e basılır.
- **Akıllı filtreleme & GİB Onaylı tekilleştirme:** Varsayılan olarak yalnızca Berat XML'lerini (`-KB-`, `-YB-`) işler (`-K-`, `-Y-`, `-DR-` atlanır; `--all-xml` ile kapatılabilir) ve aynı ETTN'de hem mükellef hem `xades:CounterSignature` içeren GİB onaylı berat varsa yalnızca GİB onaylı olanı işler (`--include-unsigned` ile tümünü dahil eder).
- **Bellek içi ZIP & Zip-bomb koruması:** `.zip` ve iç içe `.zip` içindeki XML'ler diske çıkarılmadan okunur; varsayılan `250 MB` toplam açılma boyutu limiti uygulanır.
- **Türkçe kodlama & çakışma koruması:** `utf-8-sig`, `utf-8`, `cp1254`, `iso-8859-9` sırasıyla çözülür; aynı isimli PDF'ler `dosya.pdf`, `dosya_2.pdf` olarak numaralandırılır.
- **Otomatik Excel raporu (`openpyxl`):** `Berat Bilgileri` sekmesinde dönem (`YYYY-AyAdı`) ve defter türüne (Kebir → Yevmiye) göre sıralı, `#1F4E78` başlıklı, filtreli ve donuk panelli `.xlsx` raporu üretir.

## Kurulum

```bash
git clone https://github.com/taragay-mk/edefter-berat-pdf.git
cd edefter-berat-pdf
uv sync
uv run playwright install chromium
```

## Kullanım

```bash
# Mevcut dizindeki ZIP/XML beratlarını PDF + Excel raporu olarak ./pdfs klasörüne dönüştür:
berat2pdf

# Özel klasör, alt klasör tarama, özel XSLT ve yatay PDF:
berat2pdf ./edefterler -x ./berat.xslt -o ./cikti --recursive --landscape

# Sadece Excel raporu üret (PDF atla):
berat2pdf ./edefter.zip --no-pdf --excel-out ./berat_raporu.xlsx

# Sadece PDF üret (Excel atla), onaysız kopyaları da dahil et:
berat2pdf ./edefter.zip --no-excel --include-unsigned
```

### CLI Seçenekleri
- `input_path` (opsiyonel): XML/ZIP dosyası veya klasör (varsayılan: mevcut çalışma dizini).
- `-x`, `--xsl`: XSLT şablon dosyası (verilmezse ZIP içi `berat.xslt` → `./berat.xslt`).
- `-o`, `--output`: Çıktı klasörü (varsayılan: `pdfs`).
- `--excel-out`: Özel Excel `.xlsx` çıktı dosya yolu.
- `-r`, `--recursive`: Alt klasörleri de tara.
- `--all-xml`: `-KB-`/`-YB-` berat dosya adı filtresini kapat.
- `--include-unsigned`: GİB onaylısı varken onaysız kopyayı da işle.
- `-l`, `--landscape`: Sayfaları yatay (landscape) üret.
- `--no-pdf`: PDF üretimini atla, sadece Excel üret.
- `--no-excel`: Excel raporunu atla, sadece PDF üret.

## Geliştirme ve Test

```bash
uv sync --dev
uv run ruff check src tests
uv run ruff format --check src tests
uv run pytest -v
```

## Lisans
MIT
