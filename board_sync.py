"""Refresh the public board-data payloads and check the pinned instructor roster. No PTT login or write.
Run in a directory containing index.html, market.html and optional board-cache.json.
Dependencies: Python 3.11+, lxml. Scheduled by GitHub Actions.
"""
from __future__ import annotations
import calendar, json, re, sys, time, unicodedata
from datetime import datetime, timedelta
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from urllib.parse import urljoin
from zoneinfo import ZoneInfo
from lxml import html
import calendar,re,unicodedata
from datetime import date,timedelta

JAPAN=re.compile(r'日本|北海道|道央|道北|札幌|手[稻稲]|富良野|比布|神居|カムイ|トマム|TOMAMU|星野|留[壽寿]都|二世谷|ニセコ|Niseko|朝里川|ONZE|Kiroro|キロロ|函館|藏王|蔵王|山形|湯[澤沢]|苗場|神[樂楽]|かぐら|神立|岩原|石打丸山|舞子|中里|NASPA|GALA|軽井沢|輕井澤|菅平|妙高|赤倉|池の平|池之平|黑姬|黒姫|斑尾|野[澤沢]|唐松|白馬|Hakuba|志賀高原|栂池|五[龍竜]|鹿島槍|新潟|長野|群馬|安比|八甲田|上越|佐久平|水上|丸沼|川場|片品|福島|猪苗代|岩手|青森|兵庫|岐阜',re.I)
INDOOR_SOUTH=re.compile(r'室內|室内|融創|融创|小叮噹|SPK|澳洲|澳大利亞|紐西蘭|南半球|智利|阿根廷|New Zealand|Australia',re.I)
# Complete dates and abbreviated same-month endpoints. No years are inferred
# from title; use the advertised time field and posting date for M/D rollover.
DAYS=re.compile(r'(?<!\d)(?:(20\d{2})\s*(?:[/.-]|年)\s*)?(0?[1-9]|1[0-2])\s*(?:[/.-]|月)\s*(0?[1-9]|[12]\d|3[01])(?:日)?(?!\d)(?:\s*[-–—~～至到]\s*(0?[1-9]|[12]\d|3[01])(?!\d|\s*[/月.]))?')
MONTH=re.compile(r'(?<!\d)(20\d{2})\s*(?:[/.-]|年|\s)\s*(0?[1-9]|1[0-2])\s*月?(?!\d|\s*[/.-]\s*\d)')
EXPLICIT=re.compile(r'(?<!\d)(20\d{2}|\d{2})\s*[-–—~/～]\s*(20\d{2}|\d{2})\s*(?:年\s*)?(?:雪季|season)',re.I)

def _norm(s):return unicodedata.normalize('NFKC',s or '')
def _season_label(start):return f'{start}–{str(start+1)[-2:]}'

def lesson_details(when,place,published):
    text=_norm(when)
    where=_norm(place)
    found=[];prior=None
    for m in DAYS.finditer(text):
        y,mo,d,short=m.groups()
        mo,d=int(mo),int(d)
        year=int(y) if y else prior.year if prior else published.year
        try:
            value=date(year,mo,d)
            if not y:
                if prior and value<prior-timedelta(days=180):value=value.replace(year=year+1)
                elif not prior and value<published-timedelta(days=30):value=value.replace(year=year+1)
            found.append(value);prior=value
            if short:
                end=date(value.year,value.month,int(short))
                if end>=value:found.append(end);prior=end
        except ValueError:continue
    remaining=DAYS.sub(' ',text)
    for m in MONTH.finditer(remaining):
        yr,mo=map(int,m.groups())
        try:found.append(date(yr,mo,calendar.monthrange(yr,mo)[1]))
        except ValueError:continue
    result={}
    if found:
        last=max(found);result['lesson_end']=last.isoformat()
        if JAPAN.search(where) and not INDOOR_SOUTH.search(where):
            start=last.year if last.month>=7 else last.year-1
            result['season']=_season_label(start)
    explicit=EXPLICIT.search(text)
    if explicit:
        a,b=map(int,explicit.groups());a=a+2000 if a<100 else a;b=b+2000 if b<100 else b
        if b==a+1:
            result['season']=_season_label(a)
            # Only infer the administrative boundary for recognized Japan outdoor locations.
            if not found and JAPAN.search(where) and not INDOOR_SOUTH.search(where):
                result['season_end']=date(b,6,30).isoformat()
    return result

def outdated(req,today):
    # For clear dates, remove after the final advertised lesson date. When vague,
    # only an explicitly stated old administrative season can justify removal.
    return any(req.get(k) and date.fromisoformat(req[k])<today for k in ('lesson_end','season_end'))

BASE='https://www.ptt.cc/bbs/SkiSnowboard/'
TZ=ZoneInfo('Asia/Taipei')
TAG=re.compile(r'^\[\s*([徵售])\s*\]\s*\[\s*([\u3400-\u9fff]{1,6})\s*\]\s*[:：]?\s*(\S.*)$')
URL=re.compile(re.escape(BASE)+r'M\.(\d+)\.A\.[a-fA-F0-9]+\.html$')
LABELS={
  '時間':'when','地點':'place','預算額度':'price',
  'Ski or Snowboard or 其他雪上活動或裝備':'discipline','聯絡方式':'contact',
  '此po文的有效期限':'deadline','此po文有效期限':'deadline','主揪的話與其他注意事項':'notes',
  '商品名稱':'item','商品狀態':'condition','商品價格':'price','交易方式':'method',
  '付款方式':'payment','備註':'notes'}
FIELD=re.compile(r'^\s*('+'|'.join(re.escape(k).replace(r'\ ',r'\s*') for k in sorted(LABELS,key=len,reverse=True))+r'|此\s*po\s*文\s*的?\s*有效期限|備\s*註)\s*[:︰]\s*(.*)$',re.I)
DATA=re.compile(r'(<script type="application/json" id="board-data">)(.*?)(</script>)',re.S)
def norm(s): return unicodedata.normalize('NFKC',s.replace('︰',':'))
def get_tags(title): return TAG.fullmatch(norm(title).strip())
def compact(s,limit=120):
    s=re.sub(r'https?://[^\s]+','',s)
    # Exclude contact strings, mail addresses, phone-like sequences and long free text.
    s=re.sub(r'[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}','',s)
    s=re.sub(r'(?<!\d)09\d{8}(?!\d)','',s)
    return re.sub(r'\s+',' ',s).strip()[:limit]
def parse_fields(body):
    fields={};key=None
    for line in norm(body).splitlines():
        if re.match(r'\s*(--+\s*$|※\s*發信站|＊?\s*[:：]?\s*滑雪版是訊息刊登平台)',line):break
        m=FIELD.match(line)
        if m:
            label=m.group(1)
            normalized=re.sub(r'\s+','',label).lower()
            key='deadline' if normalized.startswith('此po文') else 'notes' if normalized=='備註' else next((v for k,v in LABELS.items() if re.sub(r'\s+','',k).lower()==normalized),None)
            if key:fields[key]=m.group(2)
        elif key:fields[key]+='\n'+line
    return {k:compact(v) for k,v in fields.items()}
def expiry(text,post):
    """Only explicit day/month boundaries; unclear phrases are left unchanged."""
    x=norm(text).strip()
    if re.search(r'雪季|為止|售出|徵到或|前後|左右|不超過|之後|以前後',x):return None
    # 'now~ 2027/03/07' / '徵到12/31'
    m=re.search(r'(?<!\d)(?:(20\d{2})\s*[/.-]\s*)?(\d{1,2})\s*[/.-]\s*(\d{1,2})(?!\d)',x)
    if m:
        year=int(m[1] or post.year); month=int(m[2]);day=int(m[3])
        try:
            dt=datetime(year,month,day).date()
            if not m[1] and dt<post.date()-timedelta(days=30): dt=dt.replace(year=year+1)
            return dt.isoformat()
        except ValueError:return None
    m=re.fullmatch(r'(20\d{2})\s*[/.-]\s*(\d{1,2})',x)
    if m:
        y,mo=map(int,m.groups())
        if 1<=mo<=12:return f'{y:04d}-{mo:02d}-{calendar.monthrange(y,mo)[1]:02d}'
    return None
def make_record(title,url,author,body):
    tag=get_tags(title);match=URL.fullmatch(url)
    if not tag or not match:return None
    action,category,headline=tag.groups()
    f=parse_fields(body)
    request='when' in f or 'place' in f
    # Header is authoritative on the board listing; small whitespace variations accepted.
    if not f.get('contact') or not f.get('deadline'):return None
    if request:
        if not f.get('when') or not f.get('place'):return None
    elif category=='教練' or not f.get('condition') or (action=='售' and not f.get('price')):return None
    post=datetime.fromtimestamp(int(match[1]),TZ)
    out=dict(url=url,date=post.date().isoformat(),action=action,category=category,title=headline,author=compact(author,30))
    for k in ('when','place','price','condition','deadline','item'):
        if f.get(k):out[k]=f[k]
    if not request and not out.get('item'):out['item']=headline
    if f.get('discipline'):
        discipline=f['discipline']
        sb=bool(re.search(r'\bSB\b|snow\s*board|單板|單版|單雙',discipline,re.I))
        ski=bool(re.search(r'\bski\b|雙板|雙版|單雙',discipline,re.I))
        out['discipline']='SKI／SB' if sb and ski else 'SB' if sb else 'SKI' if ski else compact(discipline,35)
    if action=='徵' and category=='教練':out.update(lesson_details(out.get('when',''),out.get('place',''),post.date()))
    exp=expiry(out['deadline'],post)
    if exp:out['expires']=exp
    # Only a whole article with an explicit completion label is automatically closed.
    # Partial sales are not interpreted as all sold.
    if re.search(r'[\[（(【]\s*(已售出|已售|已徵到|已結案|已找到|售完|全數售出)\s*[\]）)】]|^(?:已售出|已徵到|已結案|已找到)\s*$',norm(headline),re.I) or re.fullmatch(r'[()\s]*?(已售出|售出|已徵到|已結案|已找到|全部售出|全數售出)[()\s]*',f.get('condition','')):
        out['closed']=True
    elif re.match(r'^\((?:已)?售出\)',f.get('item','')) and not re.search(r'\d+[.、]|\n',f.get('item','')):out['closed']=True
    return out
def article_body(raw):
    doc=html.fromstring(raw.decode('utf-8') if isinstance(raw,bytes) else raw)
    main=doc.xpath('//*[@id="main-content"]')
    if len(main)!=1:raise ValueError('Article page has no main-content')
    root=main[0]
    for el in root.xpath('.//*[contains(concat(" ", normalize-space(@class), " "), " article-metaline ") or contains(concat(" ", normalize-space(@class), " "), " article-metaline-right ") or contains(concat(" ", normalize-space(@class), " "), " push ")]'):
        el.drop_tree()
    return root.text_content()
def article_snapshot(raw, checked):
    """Public article preview; preserve visible text and links, not untrusted HTML.
    Omit station/IP footer and direct contact details; contact stays on PTT.
    """
    doc=html.fromstring(raw.decode('utf-8') if isinstance(raw,bytes) else raw)
    mains=doc.xpath('//*[@id="main-content"]')
    if len(mains)!=1:raise ValueError('Article preview has no main-content')
    root=mains[0]
    meta=root.xpath('.//span[contains(concat(" ",normalize-space(@class)," ")," article-meta-value ")]')
    posted=meta[-1].text_content().strip() if len(meta)>=4 else ''
    push_nodes=root.xpath('.//*[contains(concat(" ",normalize-space(@class)," ")," push ")]')
    def redact(value):
        value=re.sub(r'[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}', '[聯絡資訊請見 PTT 原文]',value)
        return re.sub(r'(?<!\d)(?:\+?886[-\s]?)?0?9\d{2}[-\s]?\d{3}[-\s]?\d{3}(?!\d)', '[聯絡資訊請見 PTT 原文]',value)
    pushes=[redact(' '.join(n.text_content().split()).strip()) for n in push_nodes]
    pushes=[re.sub(r'(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])','',line).strip() for line in pushes]
    body=article_body(raw)
    body=re.split(r'(?m)^\s*※\s*(?:發信站|文章網址|編輯:)',body,maxsplit=1)[0].strip()
    # Hide contact-field values (including continued lines), retain all other fields.
    lines=[]; in_contact=False
    for line in body.splitlines():
        match=FIELD.match(norm(line))
        if match:
            in_contact=re.sub(r'\s+','',match.group(1))=='聯絡方式'
            if in_contact:
                lines.append('聯絡方式：請透過站內信或回 PTT 原文確認。')
                continue
        elif in_contact and (not line.strip() or line.strip()=='--' or line.strip().startswith('※')):
            in_contact=False
        if not in_contact:lines.append(redact(line))
    return dict(body='\n'.join(lines).strip(),pushes=pushes,posted=posted,checked=checked)

def fetch(url,allow_missing=False):
    if not url.startswith(BASE):raise ValueError('Unexpected source URL')
    time.sleep(1.2)
    try:
        with urlopen(Request(url,headers={'User-Agent':'SkiSnowboard board index/1.0 (read-only public index)'}),timeout=25) as response:
            if not response.geturl().startswith(BASE):raise ValueError('Unexpected redirect')
            return response.read()
    except HTTPError as e:
        if allow_missing and e.code in (404,410):return None
        raise
def list_board(now,cutoff,max_pages=220):
    url=BASE+'index.html';seen=set();articles={}
    for page_num in range(max_pages):
        if url in seen:raise ValueError('Pagination loop')
        seen.add(url)
        if page_num % 10 == 0: print(f'Scanning board page {page_num+1}', flush=True)
        doc=html.fromstring(fetch(url).decode('utf-8'));rows=doc.xpath('//div[contains(concat(" ",normalize-space(@class)," ")," r-ent ")]')
        if not rows:raise ValueError('Board listing not recognized')
        dates=[]
        for row in rows:
            link=row.xpath('.//div[contains(concat(" ",normalize-space(@class)," ")," title ")]/a')
            if not link:continue
            link=link[0];title=link.text_content().strip();u=urljoin(BASE,link.get('href',''));m=URL.fullmatch(u)
            if not m:continue
            date=datetime.fromtimestamp(int(m[1]),TZ).date()
            # The sticky historical links must not trigger an early cutoff.
            # PTT sticky rows follow r-list-sep in the same container.
            if row.xpath('preceding-sibling::div[contains(concat(" ",normalize-space(@class)," ")," r-list-sep ")]'):continue
            dates.append(date)
            if date<cutoff or not get_tags(title):continue
            authors=row.xpath('.//*[contains(concat(" ",normalize-space(@class)," ")," author ")]')
            if not authors:raise ValueError('Missing article author')
            articles[u]={'title':title,'author':authors[0].text_content().strip()}
        if dates and min(dates)<cutoff:return articles
        prev=doc.xpath('//a[contains(normalize-space(.),"上頁")]/@href')
        if not prev:return articles
        url=urljoin(BASE,prev[0])
    raise ValueError('Lookback scan incomplete: increase page limit before publishing')
def embed(page,payload):
    encoded=json.dumps(payload,ensure_ascii=False,separators=(',',':')).replace('<','\\u003c').replace('>','\\u003e').replace('&','\\u0026')
    value,n=DATA.subn(lambda match:match[1]+encoded+match[3],page)
    if n!=1:raise ValueError('Missing or duplicate board-data payload')
    return value
def four_months_ago(day):
    year, month0 = divmod(day.year * 12 + day.month - 1 - 4, 12)
    month = month0 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))

def scan_cutoff(day):
    # Scan at least the current Japanese snow-season administrative start.
    season_start = date(day.year if day.month >= 7 else day.year-1, 7, 1)
    return min(four_months_ago(day), season_start)

def is_coach(record):
    return record.get('action') == '徵' and record.get('category') == '教練'

def keep_record(record, day):
    published = date.fromisoformat(record['date'])
    if not is_coach(record):
        return published >= four_months_ago(day)
    if outdated(record, day):
        return False
    # Keep known future lesson/season requests even when older than the scan window.
    return published >= scan_cutoff(day) or bool(record.get('lesson_end') or record.get('season_end'))

def eligible_meta(meta, url, day):
    match = URL.fullmatch(url)
    tag = get_tags(meta['title'])
    if not match or not tag:
        return False
    published = datetime.fromtimestamp(int(match[1]), TZ).date()
    if tag.group(1) == '徵' and tag.group(2) == '教練':
        if published >= scan_cutoff(day):
            return True
        return bool(meta.get('record') and keep_record(meta['record'], day))
    return published >= four_months_ago(day)

ROSTER_URL=BASE+'M.1761309731.A.E82.html'
RESORTS_RE=re.compile(r'const resorts=(\[.*?\]);',re.S)
ASSIGN_RE=re.compile(r'const assignments=(\[.*?\]);',re.S)
ROSTER_UPDATED_RE=re.compile(r'資料更新：\d{4}/\d{2}/\d{2}(?:（PTT名單有異動待確認）)?')
ROSTER_LINE=re.compile(r'([A-Za-z][A-Za-z0-9]+)\s*(?:[（(]([^）)]+)[）)])?\s*(?:[（(]#([a-zA-Z0-9_-]{8})\s*[）)])?')
def parse_roster(raw):
    doc=html.fromstring(raw.decode('utf-8') if isinstance(raw,bytes) else raw)
    root=doc.xpath('//*[@id="main-content"]')
    if len(root)!=1: raise ValueError('PTT roster article not recognized')
    root=root[0]
    meta=root.xpath('.//span[contains(concat(" ",normalize-space(@class)," ")," article-meta-value ")]/text()')
    if len(meta)<3 or meta[0].split()[0]!='zx87p' or meta[1]!='SkiSnowboard' or '駐場滑雪教練名單' not in meta[2]:
        raise ValueError('PTT roster author/title changed')
    season=re.search(r'(20\d{2})\s*[-–]\s*(20\d{2})',meta[2])
    if not season: raise ValueError('PTT roster season title changed')
    start_year,last_year=map(int,season.groups())
    if not (2027<=last_year<=2100 and start_year<last_year):raise ValueError('Unexpected roster season')
    body=root.text_content()
    edits=re.findall(r'※\s*編輯:\s*zx87p\s*[^\n]*?,\s*(\d{2}/\d{2}/\d{4}\s+\d{2}:\d{2}:\d{2})',body)
    if not edits: raise ValueError('PTT roster edit date missing')
    updated=max(datetime.strptime(e,'%m/%d/%Y %H:%M:%S') for e in edits).isoformat()
    country=region=area=resort=None
    history=False; resorts=[]; assignments=[]; began=False
    for line in body.splitlines():
        line=line.strip()
        if not line:continue
        if line.startswith('●'):
            began=True; country=line[1:].split(' （')[0].strip();region=area='';resort=None;continue
        if not began:continue
        if line=='--' or line.startswith('※ 發信站'):break
        if line.startswith('◎'):region=line[1:].strip();area='';resort=None;continue
        if line.startswith('○'):area=line[1:].strip();resort=None;continue
        if line.startswith('・'):
            resort=line[1:].strip();history=False
            if not resort or resort in [r['name'] for r in resorts]: raise ValueError('Duplicate or empty resort heading')
            resorts.append(dict(name=resort,country=country,region=region,area=area))
            continue
        if line=='----':history=True;continue
        m=ROSTER_LINE.fullmatch(line)
        if not m or not resort:raise ValueError('Unrecognized roster row: '+line[:80])
        coach,years,aid=m.groups()
        if years and re.fullmatch(r'#[A-Za-z0-9_-]{8}\s*',years) and not aid:
            aid=years.strip()[1:];years=''
        if years and years.startswith('#'):raise ValueError('Unrecognized introduction article')
        # User confirmed the canonical PTT ID.
        if coach.lower()=='upcj8':coach='rupcj8'
        assignments.append([len(resorts)-1,coach,years or '',aid or '',int(history)])
    if not resorts or not assignments:raise ValueError('Empty coach roster')
    return dict(resorts=resorts,assignments=assignments,updated=updated,season_start=start_year,season_end=last_year)

def json_for_js(obj):
    return '[\n'+',\n'.join(json.dumps(row,ensure_ascii=False,separators=(',',':')).replace('<','\\u003c').replace('>','\\u003e').replace('&','\\u0026') for row in obj)+'\n]'

def apply_roster(page,roster,pending=False):
    # Use the curated metadata (official links, photos, maps, aliases) in source HTML.
    original=json.loads(RESORTS_RE.search(page)[1])
    metadata={r['name']:r for r in original}
    missing=[r['name'] for r in roster['resorts'] if r['name'] not in metadata]
    if missing:raise ValueError('New resort(s) need official information: '+', '.join(missing))
    mapped=[{**metadata[r['name']],**r} for r in roster['resorts']]
    page,n=RESORTS_RE.subn(lambda m:'const resorts='+json_for_js(mapped)+';',page)
    if n!=1:raise ValueError('Invalid resort payload')
    page,n=ASSIGN_RE.subn(lambda m:'const assignments='+json_for_js(roster['assignments'])+';',page)
    if n!=1:raise ValueError('Invalid assignment payload')
    stamp=roster['updated'][:10].replace('-','/')
    page=ROSTER_UPDATED_RE.subn('資料更新：'+stamp+('（PTT名單有異動待確認）' if pending else ''),page)[0]
    end=roster['season_end']; start=end-1; short=str(end)[-2:]
    page=page.replace('2026–2027 SNOW SEASON',f'{start}–{end} SNOW SEASON')
    page=page.replace('2026–27 本季已更新',f'{start}–{short} 本季已更新')
    page=page.replace('PTT 2022–2027 駐場滑雪教練名單',f'PTT {roster["season_start"]}–{end} 駐場滑雪教練名單')
    page=page.replace('/-27$/.test(r.years)',f'/-{short}$/.test(r.years)')
    return page

def sync_roster(page,saved,raw=None):
    old=saved.get('roster')
    try:
        candidate=parse_roster(raw if raw is not None else fetch(ROSTER_URL))
        source_assignments=json.loads(ASSIGN_RE.search(page)[1])
        source_resorts=json.loads(RESORTS_RE.search(page)[1])
        prior=old['assignments'] if old else source_assignments
        prior_resorts=old['resorts'] if old else source_resorts
        if len(candidate['assignments'])<len(prior)*0.75 or len(candidate['resorts'])<len(prior_resorts)*0.75:
            raise ValueError('Unexpected large roster removal; manual review required')
        updated_page=apply_roster(page,candidate)
        print('Roster unchanged:' if (old is not None and candidate==old) else 'Roster checked:',candidate['updated'],len(candidate['resorts']),'resorts;',len(candidate['assignments']),'assignments',flush=True)
        return updated_page,candidate
    except Exception as error:
        print('::warning title=Roster needs review::'+str(error).replace('\n',' ')[:300],flush=True)
        if old:
            try:return apply_roster(page,old,pending=True),old
            except Exception:pass
        # Preserve the source roster and signal that the pinned article requires review.
        return ROSTER_UPDATED_RE.subn(lambda m:m[0].split('（')[0]+'（PTT名單有異動待確認）',page)[0],old


def refresh(directory):
    now=datetime.now(TZ)
    today=now.date()
    cutoff=scan_cutoff(today)
    recent_cutoff=now.date()-timedelta(days=7)
    cachepath=directory/'board-cache.json'
    saved=json.loads(cachepath.read_text()) if cachepath.exists() else {}
    cache=saved.get('articles',{})
    full=not saved.get('full_scan') or saved['full_scan'] < (now-timedelta(days=7)).isoformat()
    listed=list_board(now,cutoff if full else recent_cutoff)
    listed={u:meta for u,meta in listed.items() if eligible_meta(meta,u,today)}
    # Keep known, still-valid older coach requests, including across weekly full scans.
    # In incremental scans preserve records not covered by the recent listing.
    for u,meta in cache.items():
        m=URL.fullmatch(u)
        if not m or not eligible_meta(meta,u,today):
            continue
        published=datetime.fromtimestamp(int(m[1]),TZ).date()
        if published<cutoff or (not full and published<recent_cutoff):
            listed[u]={'title':meta['title'],'author':meta['author']}
    if not listed:raise ValueError('No matched posts: preserve prior snapshot for manual review')
    newcache={};rechecks=[]
    for url,meta in listed.items():
        c=cache.get(url)
        if c and c.get('title')==meta['title'] and c.get('author')==meta['author']:
            newcache[url]=c
            # One-time backfill for records cached before article previews existed.
            if c.get('record') and not c['record'].get('article'):rechecks.append(('',url))
            elif c['checked'] < (now-timedelta(hours=24)).isoformat():rechecks.append((c['checked'],url))
        else:rechecks.append(('',url))
    recent=[url for checked,url in sorted(rechecks) if not checked]
    older=[url for checked,url in sorted(rechecks) if checked][:24]
    for i,url in enumerate(recent+older):
        if i % 25 == 0: print(f'Checking article {i+1}/{len(recent+older)}', flush=True)
        meta=listed[url];raw=fetch(url,allow_missing=True)
        record=make_record(meta['title'],url,meta['author'],article_body(raw)) if raw is not None else None
        if record:record['article']=article_snapshot(raw,now.isoformat())
        newcache[url]={**meta,'checked':now.isoformat(),'record':record}
    rows=[r['record'] for r in newcache.values() if r.get('record')]
    if not rows:raise ValueError('No valid rows: preserve previous preview')
    rows=[r for r in rows if keep_record(r,today)]
    prior_count=sum(bool(v.get('record') and keep_record(v['record'],today)) for v in cache.values())
    if prior_count>=10 and len(rows)<prior_count/2:raise ValueError('Large unexpected record drop; review before publication')
    data=dict(preview=False,updated=now.date().isoformat(),scope='最近四個月徵／售；徵教練需求依上課日期與雪季剔除過期，文章定期複查。',rows=rows)
    # Prepare both pages before either is modified; writing temporary files protects each page.
    roster_page,roster=sync_roster((directory/'index.html').read_text(),saved)
    pending={directory/'index.html':embed(roster_page,data),directory/'market.html':embed((directory/'market.html').read_text().replace('收錄一年內徵／售文','收錄最近四個月徵／售文'),data)}
    pending[cachepath]=json.dumps({'full_scan':now.isoformat() if full else saved['full_scan'],'articles':newcache,'roster':roster},ensure_ascii=False,indent=2)
    for path,contents in pending.items():path.with_suffix(path.suffix+'.tmp').write_text(contents)
    for path in pending:path.with_suffix(path.suffix+'.tmp').replace(path)
    print(f'Refreshed {len(rows)} records from {len(listed)} matching posts; roster unchanged.')
if __name__=='__main__':
    refresh(Path(sys.argv[1] if len(sys.argv)>1 else '.').resolve())
