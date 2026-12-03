"""Read the no-credential Pinterest Trends public preview."""
from html.parser import HTMLParser
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.etree import ElementTree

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
        role = dict(attrs).get('role')
        if tag == 'tr' or role == 'row':
            self.row = []
            self.row_tag = tag
            self.row_depth = 0
        if self.row is not None and tag == self.row_tag:
            self.row_depth += 1
        if self.row is not None and (tag in ('td','th') or role in ('cell','columnheader','gridcell')) and self.cell is None:
            self.cell = []
            self.cell_tag = tag
            self.cell_depth = 0
        if self.cell is not None and tag == self.cell_tag:
            self.cell_depth += 1

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if self.cell is not None and tag == self.cell_tag:
            self.cell_depth -= 1
            if not self.cell_depth:
                self.row.append(' '.join(''.join(self.cell).split()))
                self.cell = None
        if self.row is not None and tag == self.row_tag:
            self.row_depth -= 1
            if not self.row_depth:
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

def google_feed():
    """Secondary public source for design and holiday topics."""
    url = 'https://trends.google.com/trending/rss?geo=US'
    with build_opener(NoRedirect()).open(url,timeout=12) as response:
        raw = response.read(1_000_000)
    try:
        root = ElementTree.fromstring(raw)
    except ElementTree.ParseError:
        raise ValueError("Google Trends did not return RSS") from None
    items = []
    for item in root.findall('./channel/item'):
        name = (item.findtext('title') or '').strip()
        if name and len(name) <= 120 and any(term in name.casefold() for term in DESIGN_TERMS):
            volume = item.findtext('{*}approx_traffic') or ''
            items.append(dict(name=name,weekly=volume[:20]))
    if not items:
        raise ValueError('No design-related keywords in Google Trends')
    return items[:10]
