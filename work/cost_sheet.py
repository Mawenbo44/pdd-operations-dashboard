"""One-sheet SKU cost exchange. All identifiers in the template are text."""
import base64
import csv
import datetime as dt
import io
import re
import zipfile
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

from cost_book import LIMIT, require, valid_date, money

HEAD=['SKU ID','商品名称','规格','生效日期','综合单价（元）','店铺 ID']
NS='http://schemas.openxmlformats.org/spreadsheetml/2006/main'
REL='http://schemas.openxmlformats.org/officeDocument/2006/relationships'
PKG='http://schemas.openxmlformats.org/package/2006/relationships'
MAX_XML_BYTES=12_000_000
MAX_XML_NODES=200_000
MAX_EXCEL_ROW=1_048_576
MAX_EXCEL_COLUMN=16_384


class _BoundedTree(ET.TreeBuilder):
    """Bound allocation while parsing, before a full worksheet tree exists."""
    def __init__(self,remaining):
        super().__init__()
        self.remaining=remaining
        self.depth=0

    def start(self,tag,attrs):
        self.remaining-=1
        self.depth+=1
        require(self.remaining>=0 and self.depth<=64,'表格结构过大，请分批导入')
        return super().start(tag,attrs)

    def end(self,tag):
        self.depth-=1
        return super().end(tag)


def _cells(row,number):
    previous=0
    message=f'第 {number} 行单元格坐标无效或重复，请核对列顺序'
    for cell in row.findall('{*}c'):
        ref=cell.get('r')
        if ref is None:
            column=previous+1
        else:
            match=re.fullmatch(r'([A-Z]{1,3})([1-9][0-9]{0,6})',ref)
            require(match and int(match[2])==number,message)
            column=0
            for letter in match[1]:
                column=26*column+ord(letter)-64
        require(previous<column<=MAX_EXCEL_COLUMN,message)
        previous=column
        require(cell.find('{*}f') is None,'请先将公式粘贴为纯数值')
        if column<=len(HEAD):
            yield chr(64+column),cell


def template(book,mid):
    dest=io.BytesIO()
    with zipfile.ZipFile(dest,'w',zipfile.ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml','''<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
        <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
        <Default Extension="xml" ContentType="application/xml"/>
        <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
        <Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
        </Types>''')
        z.writestr('_rels/.rels',f'<Relationships xmlns="{PKG}"><Relationship Id="rId1" Type="{REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        z.writestr('xl/_rels/workbook.xml.rels',f'<Relationships xmlns="{PKG}"><Relationship Id="rId1" Type="{REL}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        z.writestr('xl/workbook.xml',f'<workbook xmlns="{NS}" xmlns:r="{REL}"><sheets><sheet name="店账成本" sheetId="1" r:id="rId1"/></sheets></workbook>')
        data=[HEAD]+[[r['sku'],r['name'],r['spec'],'','',str(mid)] for r in book['catalog']]
        cols=''.join(f'<col min="{i}" max="{i}" width="{w}" customWidth="1"/>' for i,w in enumerate([24,45,28,19,22,18],1))
        out=[f'<worksheet xmlns="{NS}"><sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" state="frozen"/></sheetView></sheetViews><cols>{cols}</cols><sheetData>']
        for i,row in enumerate(data,1):
            out.append(f'<row r="{i}">')
            for letter,value in zip('ABCDEF',row):
                text=escape(re.sub(r'[\x00-\x08\x0b-\x1f]','',str(value)))
                out.append(f'<c r="{letter}{i}" t="inlineStr"><is><t>{text}</t></is></c>')
            out.append('</row>')
        out.append('</sheetData></worksheet>')
        z.writestr('xl/worksheets/sheet1.xml',''.join(out))
    return dest.getvalue()


def xlsx(blob):
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        entries=z.infolist()
        remaining=MAX_XML_BYTES
        nodes=MAX_XML_NODES
        size_error='表格过大，请分批导入'
        require(len(entries)<100 and sum(f.file_size for f in entries)<=remaining,size_error)
        require(len(set(z.namelist()))==len(entries),'工作簿中存在重复文件')
        def parse(name):
            nonlocal remaining,nodes
            info=z.getinfo(name)
            require(info.compress_type in (zipfile.ZIP_STORED,zipfile.ZIP_DEFLATED)
                    and not info.flag_bits&1,'请使用常规压缩、未加密的 Excel 工作簿')
            # Limit the decompressor's output per read, independently of ZIP metadata.
            xml=bytearray()
            with z.open(info) as fp:
                while chunk:=fp.read(min(65536,remaining+1)):
                    remaining-=len(chunk)
                    require(remaining>=0,size_error)
                    xml.extend(chunk)
            require(len(xml)==info.file_size,'工作簿数据不完整，请重新保存')
            require(b'<!' not in xml and b'\0' not in xml,'请使用标准 Excel 工作簿')
            tree=_BoundedTree(nodes)
            root=ET.fromstring(xml,parser=ET.XMLParser(target=tree))
            nodes=tree.remaining
            return root
        def text(node):
            return ''.join(t.text or '' for t in node.iter('{'+NS+'}t'))
        book=parse('xl/workbook.xml')
        require(len(book.findall('.//{*}sheet'))==1,'请仅保留成本工作表')
        origin=book.find('{*}workbookPr')
        require(origin is None or origin.get('date1904','0') in ('0','false'),'请将日期转换为 YYYY-MM-DD 文本')
        ss=[text(s) for s in parse('xl/sharedStrings.xml')] if 'xl/sharedStrings.xml' in z.namelist() else []
        number=0
        for row in parse('xl/worksheets/sheet1.xml').iter('{'+NS+'}row'):
            ref=row.get('r',str(number+1))
            require(re.fullmatch(r'[1-9][0-9]{0,6}',ref) and number<int(ref)<=MAX_EXCEL_ROW,
                    '工作表行坐标无效或重复')
            number=int(ref)
            values={}
            for col,cell in _cells(row,number):
                value=cell.findtext('{*}v','')
                kind=cell.get('t','n')
                if kind=='s':
                    require(re.fullmatch('[0-9]{1,9}',value) and int(value)<len(ss),
                            f'第 {number} 行共享文本索引无效')
                    value=ss[int(value)]
                elif kind=='inlineStr':value=text(cell)
                elif value:
                    require(kind in ('str','n','d'),'请核对单元格的日期与金额')
                    if col=='D' and kind=='n' and re.fullmatch(r'[0-9]{5}(\.0+)?',value):
                        value=(dt.date(1899,12,30)+dt.timedelta(days=int(float(value)))).isoformat()
                    if col=='A' and kind=='n':
                        require(len(value)<=15,'长 SKU 编号请用文本格式')
                require(len(value)<=32767,f'第 {number} 行单元格内容过长')
                values[col]=value
            yield [values.get(k,'') for k in 'ABCDEF']


def decode(encoded,mid):
    try:
        blob=base64.b64decode(encoded,validate=True)
        require(len(blob)<=700000,'文件超过 700 KB，请拆成多个文件导入')
        if blob.startswith(b'PK'):
            rows=iter(xlsx(blob))
        else:
            try:raw=blob.decode('utf-8-sig')
            except UnicodeError:raw=blob.decode('gb18030')
            rows=iter(csv.reader(io.StringIO(raw)))
        require(list(next(rows))[:6]==HEAD,'请使用本页下载的六列模板，保留表头')
        result=[]
        for i,row in enumerate(rows,2):
            if not any(row):continue
            require(len(row)>=6,f'第 {i} 行缺列，请保留店铺 ID')
            sku,_,_,day,price,shop=[str(x).strip() for x in row[:6]]
            if not price and not day:continue
            require(shop==str(mid),f'第 {i} 行不属于当前店铺')
            try:
                valid_date(day)
                money(price)
            except ValueError as err:raise ValueError(f'第 {i} 行，{err}') from err
            result.append(dict(sku=sku,day=day,price=price))
            require(len(result)<=LIMIT,'一次最多填写 2000 条，请分批导入')
        require(result,'请在模板中填写生效日期和综合单价')
        return result
    except (ValueError,UnicodeError) as e:
        if type(e) is ValueError:raise
        raise ValueError('请重新保存为 Excel 或 CSV 格式') from e
    except Exception as e:
        raise ValueError('无法读取表格，请核对模板和文件格式') from e
