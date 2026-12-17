# edefter-berat-pdf (`berat2pdf`)

GİB e-Defter Berat `.xml` ve (iç içe) `.zip` dosyalarını Java/JVM veya `wkhtmltopdf` olmadan **SaxonC (`saxonche`) + Playwright (Headless Chromium)** ile PDF'e dönüştüren modern Python CLI aracı.

## Özellikler
- **Sıfır JVM, tek oturum yüksek performans:** `saxonche` ile XSLT şablonu yalnızca 1 kez derlenir; Playwright Chromium oturumu yalnızca 1 kez açılır ve HTML `page.set_content()` üzerinden doğrudan bellekten PDF'e basılır (diske geçici `.html` yazılmaz).
- **Bellek içi XML & iç içe ZIP okuma:** Hem tekil `.xml` hem `.zip` (ve `.zip` içinde `.zip`) arşivleri diske açılmadan bellek içinde işlenir; varsayılan `250 MB` toplam açılma boyutuyla zip-bomb koruması içerir.
- **Türkçe kodlama dayanıklılığı:** XML baytları sırasıyla `utf-8-sig`, `utf-8`, `cp1254`, `iso-8859-9` ile çözülür.
- **Çakışma koruması:** Farklı ZIP veya alt klasörlerden gelen aynı isimli XML'ler için PDF üzerine yazılmaz (`dosya.pdf`, `dosya_2.pdf`, ...).
- **Dayanıklı toplu işlem & Rich arayüz:** Hatalı bir XML batch'i durdurmaz; `typer` + `rich` ile ilerleme çubuğu, dosya bazlı durum ve özet tablo gösterir, hata varsa exit code `1` döner.

## Kurulum

```bash
git clone https://github.com/taragay-mk/edefter-berat-pdf.git
cd edefter-berat-pdf
uv sync
uv run playwright install chromium
```

*(Sistemde `chromium` / `google-chrome` zaten kuruluysa `berat2pdf` otomatik olarak onu da kullanabilir veya `PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH` ile belirtilebilir.)*

## Kullanım

```bash
# Mevcut dizindeki XML/ZIP dosyalarını ./berat.xslt ile ./pdfs klasörüne dönüştür:
berat2pdf

# Özel girdi yolu, XSLT şablonu, çıktı klasörü, alt klasör tarama ve yatay sayfa:
berat2pdf ./beratlar --xsl ./berat.xslt --output ./cikti_pdf --recursive --landscape

# Tek bir ZIP veya XML dosyasını dönüştürme:
berat2pdf ./2026_10_berat.zip -x ./berat.xslt -o ./pdfs -l
```

### CLI Seçenekleri
- `input_path` (opsiyonel): XML/ZIP dosyası veya klasör (varsayılan: mevcut çalışma dizini).
- `-x`, `--xsl`: XSLT şablon dosyası (varsayılan: `berat.xslt`).
- `-o`, `--output`: PDF çıktı klasörü (varsayılan: `pdfs`).
- `-r`, `--recursive`: Alt klasörleri de tara (varsayılan: `False`).
- `-l`, `--landscape`: Sayfaları yatay (landscape) üret (varsayılan: `False`).

## Geliştirme ve Test

```bash
uv sync --dev
uv run ruff check src tests
uv run ruff format --check src tests
uv run pytest -v
```

## Lisans
MIT
