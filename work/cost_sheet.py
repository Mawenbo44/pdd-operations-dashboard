"""One-sheet SKU cost exchange. All identifiers in the template are text."""
import base64
import csv
import datetime as dt
import io
import re
import unicodedata
import zipfile
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

from cost_book import LIMIT, require, valid_date, money, product_group

HEAD=['SKU ID','商品名称','规格','生效日期','综合单价（元）','店铺 ID']
EXCEL_HEAD=HEAD+['商品 ID','最早缺成本日']
WIDTHS=(24,38,27,17,19,18,21,19)
EPOCH=dt.date(1899,12,30)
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
        if column<=len(EXCEL_HEAD):
            yield chr(64+column),cell


def _styles():
    """One small, fixed palette regardless of the number of products."""
    colors=('18364B','845213','FFFFFF','EDF5FA','FFF0BF')
    fills=''.join(f'<fill><patternFill patternType="solid"><fgColor rgb="FF{color}"/></patternFill></fill>'
                  for color in colors)
    def xf(font,fill,fmt,align,wrap=0,border=0):
        return (f'<xf fontId="{font}" fillId="{fill}" borderId="{border}" numFmtId="{fmt}" xfId="0" '
                'applyFont="1" applyFill="1" applyBorder="1" applyNumberFormat="1" applyAlignment="1">'
                f'<alignment horizontal="{align}" vertical="center" wrapText="{wrap}"/></xf>')
    styles=[
        '<xf fontId="0" fillId="0" borderId="0" numFmtId="0" xfId="0"/>',
        xf(1,2,0,'center'),xf(1,3,0,'center'),  # headings and editable headings
        xf(0,4,49,'left',1),xf(0,5,49,'left',1),  # product bands, including text IDs
        xf(2,6,164,'center',border=1),xf(2,6,2,'right',border=1),  # effective date and price
        xf(0,4,164,'center'),xf(0,5,164,'center'),
    ]
    return f'''<styleSheet xmlns="{NS}">
        <numFmts count="1"><numFmt numFmtId="164" formatCode="yyyy-mm-dd"/></numFmts>
        <fonts count="3">
          <font><sz val="10"/><color rgb="FF18364B"/><name val="Arial"/></font>
          <font><b/><sz val="10"/><color rgb="FFFFFFFF"/><name val="Arial"/></font>
          <font><sz val="10"/><color rgb="FF17488D"/><name val="Arial"/></font>
        </fonts>
        <fills count="{2+len(colors)}"><fill><patternFill patternType="none"/></fill>
          <fill><patternFill patternType="gray125"/></fill>{fills}</fills>
        <borders count="2"><border><left/><right/><top/><bottom/><diagonal/></border>
          <border><left/><right style="thin"><color rgb="FFE6D39B"/></right><top/>
            <bottom style="thin"><color rgb="FFE6D39B"/></bottom><diagonal/></border>
        </borders>
        <cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
        <cellXfs count="{len(styles)}">{''.join(styles)}</cellXfs>
        <cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
    </styleSheet>'''


def _height(row):
    def lines(value,width):
        used=sum(2 if unicodedata.east_asian_width(c) in 'WFA' else 1 for c in value)
        return 1+used//(width-3)+value.count('\n')
    return min(400,8+15*max(lines(str(value),width) for value,width in zip(row,WIDTHS)))


def _selection(book,selection):
    if selection is None:return book['catalog']
    require(set(selection)=={'revision','skus'},'请从成本列表选择导出范围')
    require(selection['revision']==book['revision'],'成本或订单已更新，请刷新后再导出')
    skus=selection['skus']
    require(type(skus)==list and 0<len(skus)<=LIMIT and all(type(s)==str for s in skus),
            '每次请选择 1 至 2000 个 SKU')
    # Preserve the server's product grouping even when checked in a different order.
    wanted=set(skus)
    rows=[r for r in book['catalog'] if r['sku'] in wanted]
    require(len(rows)==len(wanted)==len(skus),'SKU 重复或不属于当前店铺，请重新选择')
    return rows


def template(book,mid,selection=None):
    products={}
    for row in _selection(book,selection):
        products.setdefault(product_group(row),[]).append(row)
    dest=io.BytesIO()
    with zipfile.ZipFile(dest,'w',zipfile.ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml','''<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
        <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
        <Default Extension="xml" ContentType="application/xml"/>
        <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
        <Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>
        <Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
        </Types>''')
        z.writestr('_rels/.rels',f'<Relationships xmlns="{PKG}"><Relationship Id="rId1" Type="{REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        z.writestr('xl/_rels/workbook.xml.rels',f'<Relationships xmlns="{PKG}"><Relationship Id="rId1" Type="{REL}/worksheet" Target="worksheets/sheet1.xml"/><Relationship Id="rId2" Type="{REL}/styles" Target="styles.xml"/></Relationships>')
        z.writestr('xl/styles.xml',_styles())
        z.writestr('xl/workbook.xml',f'<workbook xmlns="{NS}" xmlns:r="{REL}"><sheets><sheet name="店账成本" sheetId="1" r:id="rId1"/></sheets></workbook>')
        cols=''.join(f'<col min="{i}" max="{i}" width="{w}" customWidth="1"/>' for i,w in enumerate(WIDTHS,1))
        last=sum(map(len,products.values()))+1
        out=[f'<worksheet xmlns="{NS}"><dimension ref="A1:H{last}"/>'
             '<sheetViews><sheetView workbookViewId="0" showGridLines="0">'
             '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
             f'</sheetView></sheetViews><cols>{cols}</cols><sheetData>']
        def write(i,row,styles):
            out.append(f'<row r="{i}" ht="{26 if i==1 else _height(row)}" customHeight="1">')
            for letter,value,style in zip('ABCDEFGH',row,styles):
                if letter=='H' and i>1 and value:
                    serial=(dt.date.fromisoformat(value)-EPOCH).days
                    out.append(f'<c r="H{i}" s="{style}"><v>{serial}</v></c>')
                    continue
                text=escape(re.sub(r'[\x00-\x08\x0b-\x1f\ufffe\uffff]','',str(value)))
                out.append(f'<c r="{letter}{i}" s="{style}" t="inlineStr"><is><t>{text}</t></is></c>')
            out.append('</row>')
        write(1,EXCEL_HEAD,(1,1,1,2,2,1,1,1))
        i=2
        for group,rows in enumerate(products.values()):
            band=group%2
            ref=3+band
            for r in rows:
                spec=r['spec']
                edit=(5,6)
                if r.get('supplement'):
                    unit='1 元' if r['supplement'].get('denomination')==100 else '1 分'
                    spec=f'补差价按 {unit} 计价，D、E 列留空。请在成本页单独选择成本计法。'+(spec or '')
                    edit=(ref,ref)
                write(i,(r['sku'],r['name'],spec,'','',str(mid),r.get('goods_id',''),r.get('first') or ''),
                      (ref,ref,ref,*edit,ref,ref,7+band))
                i+=1
        out.append('</sheetData>')
        if products:
            out.append(f'''<autoFilter ref="A1:H{last}"/>
            <dataValidations count="2">
              <dataValidation type="date" allowBlank="1" showInputMessage="1" showErrorMessage="1"
                prompt="按实际成本生效日填写，例如 2026-01-08" error="请填写有效的生效日期" sqref="D2:D{last}">
                <formula1>{(dt.date(2000,1,1)-EPOCH).days}</formula1><formula2>{(dt.date(2100,12,31)-EPOCH).days}</formula2>
              </dataValidation>
              <dataValidation type="custom" allowBlank="1" showInputMessage="1" showErrorMessage="1"
                prompt="每件含包装和快递的综合成本（元）" error="请填写非负数，最多两位小数" sqref="E2:E{last}">
                <formula1>AND(ISNUMBER(E2),E2&gt;=0,E2&lt;=99999999.99,ROUND(E2,2)=E2)</formula1>
              </dataValidation>
            </dataValidations>''')
        out.append('</worksheet>')
        z.writestr('xl/worksheets/sheet1.xml',''.join(out))
    return dest.getvalue()


def xlsx(blob,*,numbered=False):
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
                        value=(EPOCH+dt.timedelta(days=int(value.split('.')[0]))).isoformat()
                    # OOXML date cells may serialize a calendar date as midnight.
                    # Do not shift to another zone or silently truncate a time of day.
                    if col=='D' and kind=='d' and re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T00:00:00(?:\.0+)?Z?',value):
                        value=value[:10]
                    if col in 'AFG' and kind=='n':
                        require(len(value)<=15,f'第 {number} 行长编号请用文本格式')
                require(len(value)<=32767,f'第 {number} 行单元格内容过长')
                values[col]=value
            result=[values.get(k,'') for k in 'ABCDEFGH']
            yield (number,result) if numbered else result


def decode(encoded,mid,*,with_source=False):
    try:
        blob=base64.b64decode(encoded,validate=True)
        require(len(blob)<=700000,'文件超过 700 KB，请拆成多个文件导入')
        if blob.startswith(b'PK'):
            rows=xlsx(blob,numbered=True)
        else:
            try:raw=blob.decode('utf-8-sig')
            except UnicodeError:raw=blob.decode('gb18030')
            rows=enumerate(csv.reader(io.StringIO(raw)),1)
        _,header=next(rows,(None,None))
        require(header and header[:6]==HEAD,'请使用本页导出的成本表，保留原表头')
        product=len(header)>6 and header[6]=='商品 ID'
        require(product or not any(header[6:]),'请保留成本表的商品 ID 列和原表头')
        result=[]
        for i,row in rows:
            if not any(row):continue
            require(len(row)>=6,f'第 {i} 行缺列，请保留店铺 ID')
            sku,_,_,day,price,shop=[str(x).strip() for x in row[:6]]
            if not price and not day:continue
            require(shop==str(mid),f'第 {i} 行不属于当前店铺')
            require(sku,f'第 {i} 行缺少 SKU ID')
            require(price and day,f'第 {i} 行请同时填写生效日期和综合单价，不改价请两列都留空')
            try:
                valid_date(day)
                money(price)
            except ValueError as err:raise ValueError(f'第 {i} 行，{err}') from err
            item=dict(sku=sku,day=day,price=price)
            if with_source:item['sheet_row']=i
            if product:
                require(len(row)>6,f'第 {i} 行请保留商品 ID 列')
                if with_source or row[6].strip():item['goods_id']=row[6].strip()
            result.append(item)
            require(len(result)<=LIMIT,'一次最多填写 2000 条，请分批导入')
        require(result,'请在模板中填写生效日期和综合单价')
        return result
    except (ValueError,UnicodeError) as e:
        if type(e) is ValueError:raise
        raise ValueError('请重新保存为 Excel 或 CSV 格式') from e
    except Exception as e:
        raise ValueError('无法读取表格，请核对模板和文件格式') from e
