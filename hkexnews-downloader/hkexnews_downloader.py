"""
hkexnews_downloader.py — HKEXnews 披露易底层下载引擎
=====================================================
直接对接披露易（HKEXnews）底层数据接口，实现公告元数据检索与 PDF 直链下载。

【支持的股票】港交所主板 + 创业板（GEM）全部上市公司
【数据来源】https://www1.hkexnews.hk/search/titlesearch.xhtml

【关键接口】
  接口 A（股票字典）:
    活跃股票: GET /ncms/script/eds/tierone_c.json?_={timestamp}  （中文名）
    休市股票: GET /ncms/script/eds/tiertwo_c.json?_={timestamp}  （中文名）
    → 从 JSON 数组中找到 "c":"00700" 对应条目的 "i" 即内部 ID

  接口 B（公告搜索）:
    POST /search/titlesearch.xhtml
    Content-Type: application/x-www-form-urlencoded
    Referer: https://www1.hkexnews.hk/search/titlesearch.xhtml?lang=zh
    → 返回 HTML 页面，通过 CSS Selector 解析
"""

import os
import re
import json
import time
import requests
import pandas as pd
from datetime import datetime, date
from typing import List, Dict, Optional, Tuple
from html import unescape


class HkexNewsDownloader:
    """披露易公告下载器"""

    def __init__(self, download_dir: str = "downloads/hkexnews"):
        self.download_dir = download_dir
        self.base_url = "https://www1.hkexnews.hk"
        self.search_url = f"{self.base_url}/search/titlesearch.xhtml"
        # 股票字典
        # activestock_sehk_e.json → 英文章名（n字段）
        # activestock_sehk_c.json → 中文章名（n字段）
        self.stock_list_e_url = f"{self.base_url}/ncms/script/eds/activestock_sehk_e.json"
        self.stock_list_c_url = f"{self.base_url}/ncms/script/eds/activestock_sehk_c.json"

        os.makedirs(download_dir, exist_ok=True)

        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Referer": f"{self.base_url}/search/titlesearch.xhtml?lang=zh",
        })

        # 公告类型 → documentType 值
        self.doc_types = {
            "annual_report":    "001",   # 年报
            "interim_report":   "002",   # 中报
            "quarterly_report": "003",   # 季报
            "agm":              "004",   # 股东会议
            "proxy_form":       "005",   # 代表委任表格
            "all":              "-1",    # 全部
        }

        self.doc_type_labels = {
            "001": "年报 / Annual Report",
            "002": "中报 / Interim Report",
            "003": "季报 / Quarterly Report",
            "004": "股东大会公告",
            "005": "代表委任表格",
            "-1":  "全部类型",
        }

        # 股票信息缓存: code → {stockId, name_cn}
        self._stock_cache: Dict[str, Dict] = {}

    # ──────────────────────────────────────────────────────────────
    # 股票字典（接口 A）
    # ──────────────────────────────────────────────────────────────

    def _load_stock_cache(self, force: bool = False) -> None:
        """
        从 tierone_c.json + tiertwo_c.json 加载全部股票到内存
        同时写入本地缓存文件（24h 有效）
        """
        if self._stock_cache and not force:
            return

        cache_file = os.path.join(self.download_dir, ".stock_cache.json")
        if os.path.exists(cache_file):
            age = time.time() - os.path.getmtime(cache_file)
            if age < 86400:
                with open(cache_file, encoding="utf-8") as f:
                    self._stock_cache = json.load(f)
                print(f"[股票缓存] 加载 {len(self._stock_cache)} 只（来自缓存）")
                return

        self._stock_cache = {}
        ts = str(int(time.time() * 1000))

        # 加载英文章名（主数据源）
        try:
            resp_e = self.session.get(f"{self.stock_list_e_url}?_={ts}", timeout=30)
            resp_e.raise_for_status()
            stocks_e = resp_e.json()
            if isinstance(stocks_e, list):
                for item in stocks_e:
                    code = item.get("c", "")
                    if code:
                        self._stock_cache[code] = {
                            "stockId": str(item.get("i", "")),
                            "name_en": item.get("n", ""),   # 英文章名
                        }
            print(f"[股票缓存] 英文 {len(stocks_e)} 只已加载")
        except Exception as e:
            print(f"[股票缓存] 英文列表加载失败: {e}")

        # 加载中文章名（合并）
        try:
            resp_c = self.session.get(f"{self.stock_list_c_url}?_={ts}", timeout=30)
            resp_c.raise_for_status()
            stocks_c = resp_c.json()
            merged = 0
            if isinstance(stocks_c, list):
                for item in stocks_c:
                    code = item.get("c", "")
                    if code and code in self._stock_cache:
                        self._stock_cache[code]["name_cn"] = item.get("n", "")
                        merged += 1
            print(f"[股票缓存] 中文 {len(stocks_c)} 只已合并（{merged} 只匹配）")
        except Exception as e:
            print(f"[股票缓存] 中文列表加载失败: {e}")

        print(f"[股票缓存] 共 {len(self._stock_cache)} 只")

        if self._stock_cache:
            os.makedirs(os.path.dirname(cache_file), exist_ok=True)
            with open(cache_file, "w", encoding="utf-8") as f:
                json.dump(self._stock_cache, f, ensure_ascii=False, indent=2)
            print(f"[股票缓存] 已写入本地缓存，共 {len(self._stock_cache)} 只")

    def get_stock_id(self, stock_code: str) -> Optional[str]:
        """
        根据股票代码获取内部 stockId

        Args:
            stock_code: 5位港股代码，如 "00175"、"00700"

        Returns:
            stockId 字符串（如 "7609"），未找到返回 None
        """
        self._load_stock_cache()
        info = self._stock_cache.get(stock_code)
        return info["stockId"] if info else None

    def get_stock_info(self, stock_code: str) -> Optional[Dict]:
        """获取股票基本信息"""
        self._load_stock_cache()
        info = self._stock_cache.get(stock_code)
        if info:
            return {"stock_code": stock_code, **info}
        return None

    def search_stock(self, keyword: str) -> List[Dict]:
        """
        搜索股票（代码或中文名称模糊匹配）

        Args:
            keyword: 股票代码或中文名称关键词

        Returns:
            匹配的股票列表 [{"stock_code", "stockId", "name_cn", "name_en"}, ...]
        """
        self._load_stock_cache()
        kw = keyword.lower()
        results = []
        for code, info in self._stock_cache.items():
            name_cn = info.get("name_cn", "").lower()
            name_en = info.get("name_en", "").lower()
            if kw in code.lower() or kw in name_cn or kw in name_en:
                results.append({"stock_code": code, **info})
                if len(results) >= 20:
                    break
        return results

    # ──────────────────────────────────────────────────────────────
    # 公告搜索（接口 B — POST + HTML 解析）
    # ──────────────────────────────────────────────────────────────

    def _build_post_payload(
        self,
        stock_id: str = "",
        start_date: str = "",   # YYYYMMDD 格式（无横杠）
        end_date: str = "",     # YYYYMMDD 格式（无横杠）
        document_type: str = "-1",
        title_keyword: str = "",
        lang: str = "ZH",
    ) -> Dict[str, str]:
        """
        构建 POST 表单数据
        """
        return {
            "lang":          lang,
            "category":      "0",
            "market":        "SEHK",
            "searchType":    "0",
            "documentType":  document_type,
            "t1code":        "-2",
            "t2Gcode":      "-2",
            "t2code":       "-2",
            "stockId":       stock_id,
            "from":          start_date,
            "to":            end_date,
            "MB-Daterange":  "0",
            "title":         title_keyword,
        }

    def _parse_json_announcements(self, result_str: str, stock_code: str = "") -> List[Dict]:
        """
        解析 titleSearchServlet.do GET 接口返回的 JSON 字符串，提取公告记录

        API 返回字段:
          STOCK_CODE, STOCK_NAME, DATE_TIME, TITLE, LONG_TEXT, FILE_LINK, FILE_TYPE, FILE_SIZE
        """
        announcements = []
        try:
            records = json.loads(result_str)
            for item in records:
                file_link = item.get("FILE_LINK", "")
                pdf_url = (
                    f"{self.base_url}{file_link}"
                    if file_link and file_link.startswith("/")
                    else file_link if file_link.startswith("http") else ""
                )
                # 清理 HTML 标签（如 <br/>）
                import re as _re
                stock_code_raw = item.get("STOCK_CODE", stock_code) or stock_code
                # 按 <br/> 分割，取第一段，然后只保留数字部分作为股票代码
                stock_code_clean = _re.sub(r'<[^>]+>', ' ', stock_code_raw).strip()
                import re as _re2
                digits = _re2.findall(r'\d{5}', stock_code_clean)
                stock_code_clean = digits[0] if digits else stock_code_clean.split()[0] if stock_code_clean else stock_code

                announcements.append({
                    "title":      item.get("TITLE", ""),
                    "title_zh":   item.get("LONG_TEXT", ""),
                    "stock_code":  stock_code_clean,
                    "stock_name":  _re.sub(r'<[^>]+>', '', item.get("STOCK_NAME", "")).strip(),
                    "date_time":   item.get("DATE_TIME", ""),
                    "file_type":   item.get("FILE_TYPE", ""),
                    "file_size":   item.get("FILE_SIZE", ""),
                    "pdf_url":     pdf_url,
                    "file_link":   file_link,
                })
        except Exception as e:
            print(f"[JSON 解析失败] {e}")
        return announcements

    def query_announcements(
        self,
        stock_code: str = "",
        stock_id: str = "",
        start_date: str = "",   # YYYYMMDD
        end_date: str = "",     # YYYYMMDD
        document_type: str = "-1",
        title_keyword: str = "",
        lang: str = "ZH",
    ) -> Tuple[List[Dict], int]:
        """
        查询公告列表。使用"Load More"机制：
          Step 1: POST 建立 session，拿到总记录数
          Step 2: GET titleSearchServlet.do?rowRange=9999，一次拿全部

        Args:
            stock_code:    股票代码（5位），用于标注
            stock_id:      内部 stockId（来自 get_stock_id）
            start_date:    开始日期 YYYYMMDD（如 "20240301"）
            end_date:      结束日期 YYYYMMDD（如 "20240420"）
            document_type: 公告类型，见 doc_types
            title_keyword: 标题关键词
            lang:          ZH=中文 / EN=英文

        Returns:
            (公告列表, 总记录数)
        """
        try:
            # Step 1: POST 建立 session，获取总记录数
            payload = self._build_post_payload(
                stock_id=stock_id,
                start_date=start_date,
                end_date=end_date,
                document_type=document_type,
                title_keyword=title_keyword,
                lang=lang,
            )
            resp_post = self.session.post(
                self.search_url,
                data=payload,
                timeout=30,
            )
            resp_post.raise_for_status()

            # Step 2: GET titleSearchServlet.do，用大 rowRange 一次拿全部
            # 关键参数：category=0, documentType=-1, rowRange=9999
            resp_get = self.session.get(
                f"{self.base_url}/search/titleSearchServlet.do",
                params={
                    "sortDir":        "0",
                    "sortByOptions":  "DateTime",
                    "category":       "0",
                    "market":         "SEHK",
                    "stockId":        stock_id,
                    "documentType":   document_type,
                    "fromDate":       start_date,
                    "toDate":         end_date,
                    "title":          title_keyword,
                    "searchType":     "0",
                    "t1code":         "-2",
                    "t2Gcode":       "-2",
                    "t2code":        "-2",
                    "rowRange":       "9999",
                    "lang":           lang,
                },
                timeout=30,
                headers={
                    "Referer": self.search_url + "?lang=zh",
                },
            )
            resp_get.raise_for_status()

            data = resp_get.json()
            result_str = data.get("result", "[]")
            total = int(data.get("recordCnt", 0))

            announcements = self._parse_json_announcements(result_str, stock_code)
            return announcements, total

        except Exception as e:
            print(f"[搜索失败] {e}")
            return [], 0

    # ──────────────────────────────────────────────────────────────
    # 日期格式辅助
    # ──────────────────────────────────────────────────────────────

    @staticmethod
    def date_to_yyyymmds(d: datetime) -> str:
        """datetime → YYYYMMDD 字符串"""
        return d.strftime("%Y%m%d")

    @staticmethod
    def date_to_yyyymmds_range(start: datetime, end: datetime) -> Tuple[str, str]:
        """(datetime, datetime) → (start_YYYYMMDD, end_YYYYMMDD)"""
        return start.strftime("%Y%m%d"), end.strftime("%Y%m%d")

    # ──────────────────────────────────────────────────────────────
    # PDF 下载
    # ──────────────────────────────────────────────────────────────

    def download_pdf(
        self,
        pdf_url: str,
        filename: str,
        stock_code: str = "",
        company_name: str = "",
    ) -> str:
        """
        下载 PDF 文件

        Args:
            pdf_url:     PDF 直链
            filename:    保存文件名
            stock_code:  股票代码（用于建子目录）
            company_name: 公司名称（加在文件名前缀）

        Returns:
            成功返回文件路径，失败返回空字符串
        """
        if not pdf_url:
            return ""

        save_dir = os.path.join(self.download_dir, stock_code) if stock_code \
            else self.download_dir
        os.makedirs(save_dir, exist_ok=True)

        # 清理文件名特殊字符
        safe_name = "".join(c for c in filename if c not in '\\/:*?"<>|').strip()
        safe_name = re.sub(r'\s+', '_', safe_name)  # 空格/换行 → 下划线

        # 公司名称作为前缀
        if company_name:
            safe_name = f"{company_name}_{safe_name}"

        if not safe_name.lower().endswith(".pdf"):
            safe_name += ".pdf"

        # Linux 文件名最长 255 字符
        max_len = 200  # 留 55 给目录路径
        if len(safe_name) > max_len:
            safe_name = safe_name[:max_len]

        fpath = os.path.join(save_dir, safe_name)

        if os.path.exists(fpath):
            print(f"[跳过] {safe_name} 已存在")
            return fpath

        try:
            resp = self.session.get(pdf_url, timeout=60)
            resp.raise_for_status()
            with open(fpath, "wb") as f:
                f.write(resp.content)
            size_mb = len(resp.content) / 1024 / 1024
            print(f"[下载] {safe_name} ({size_mb:.1f} MB)")
            return fpath
        except Exception as e:
            print(f"[下载失败] {filename}: {e}")
            return ""

    def download_reports(
        self,
        announcements: List[Dict],
        stock_code: str = "",
        company_name: str = "",
        skip_existing: bool = True,
    ) -> List[str]:
        """批量下载公告 PDF"""
        downloaded = []
        for ann in announcements:
            pdf_url = ann.get("pdf_url", "")
            if not pdf_url:
                continue
            title = ann.get("title", "unknown")
            fpath = self.download_pdf(pdf_url, title, stock_code, company_name)
            if fpath:
                downloaded.append(fpath)
            time.sleep(1)
        return downloaded
