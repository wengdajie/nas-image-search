"""Read the no-credential Pinterest Trends public preview."""
from html.parser import HTMLParser
from urllib.request import HTTPRedirectHandler, Request, build_opener

TRENDS_URL = 'https://trends.pinterest.com/?trendsForPins=1'
DESIGN_TERMS = ('wallpaper', 'lockscreen', 'background', 'aesthetic', 'color', 'pattern', 'texture',
                'christmas', 'holiday', 'winter', 'summer', 'halloween', 'spring', 'fall',
                '壁纸', '锁屏', '背景', '图案', '圣诞', '春节')


class TrendRows(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.row = None
        self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == 'tr':
            self.row = []
        if tag in ('td', 'th') and self.row is not None:
            self.cell = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in ('td', 'th') and self.row is not None and self.cell is not None:
            self.row.append(' '.join(''.join(self.cell).split()))
            self.cell = None
        if tag == 'tr' and self.row is not None:
            self.rows.append(self.row)
            self.row = None
            self.cell = None


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def parse_trends(html):
    parser = TrendRows()
    parser.feed(html)
    rows = {}
    for row in parser.rows:
        if len(row) < 2:
            continue
        name, weekly = row[:2]
        if 1 <= len(name) <= 120 and len(weekly) <= 20 and '%' in weekly and any(ch.isdigit() for ch in weekly):
            rows.setdefault(name.casefold(), dict(name=name, weekly=weekly))
    if not rows:
        raise ValueError('No public keyword rows in Pinterest preview')
    return sorted(rows.values(), key=lambda row: not any(term in row['name'].casefold() for term in DESIGN_TERMS))[:10]


def fetch_feed():
    request_ = Request(TRENDS_URL, headers={'Accept': 'text/html', 'Accept-Language': 'en-US,en;q=0.9',
                                            'User-Agent': 'NAS-Gallery/1.0'})
    with build_opener(NoRedirect()).open(request_, timeout=12) as response:
        raw = response.read(4_000_001)
    if len(raw) > 4_000_000:
        raise ValueError('Public preview exceeded response limit')
    return parse_trends(raw.decode('utf-8', errors='replace'))
