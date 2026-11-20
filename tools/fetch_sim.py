#!/usr/bin/env python3
"""
fetch_sim.py - run the background half of the addon's Fetch PDF from a Terminal,
on this computer's network (so campus IP access applies), and print what the
addon would do.

It mirrors StrategyAgent.lua: follow the link (and HTML redirect pages), spot a
bot check (status 202 / WAF header) or an EBSCO viewer page, look for the PDF the
page lists (Brill: the full-text /downloadpdf/ address, never the preview),
download it and check it really is a PDF.

It never clicks anything and never tries to get past a check: when only a real
browser can get the PDF, it says "would offer Open in PDF Preview".

Examples
  python3 fetch_sim.py --doi 10.1515/libri-2020-0018
  python3 fetch_sim.py --url "https://<alma link from the Bowdoin access card>"
  python3 fetch_sim.py --doi 10.1163/xxxx --save test.pdf     (keep the PDF if one downloads)
"""
import argparse
import html
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from http.cookiejar import CookieJar

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) ILLiad-CitationCheck/2.2"   # same as the addon
jar = CookieJar()
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))


def get(url, accept, referer=None):
    headers = {"User-Agent": UA, "Accept": accept}
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    try:
        r = opener.open(req, timeout=40)
        body = r.read()
        return r.status, r.geturl(), (r.headers.get("Content-Type") or ""), dict(r.headers), body
    except urllib.error.HTTPError as e:
        return e.code, e.geturl(), (e.headers.get("Content-Type") or ""), dict(e.headers), e.read()


def host(u):
    return urllib.parse.urlparse(u).hostname or ""


def is_bot_check(status, headers, length):
    h = {k.lower(): v for k, v in headers.items()}
    if h.get("x-amzn-waf-action"):
        return True
    if h.get("cf-mitigated", "").lower() == "challenge":
        return True
    return status == 202 and length < 1000


def is_ebsco(u):
    h = host(u).lower()
    return h in ("ebsco.com", "ebscohost.com") or h.endswith(".ebsco.com") or h.endswith(".ebscohost.com")


def is_preview(u):
    return "/previewpdf/" in u.lower()


def brill_pdfs(u):
    m = re.match(r"^(https?://[\w.\-]*brill\.com)(/[^?#]*)", u)
    if not m:
        return []
    base, path = m.groups()
    path = re.sub(r"^/previewpdf/", "/downloadpdf/", path)
    rest = (re.match(r"^/downloadpdf(/.+)\.(pdf|xml)$", path) or re.match(r"^/(?:display|view)(/.+)\.xml$", path))
    if not rest:
        return []
    r = rest.group(1)
    return [base + "/downloadpdf" + r + ".pdf", base + "/downloadpdf" + r + ".xml"]


def degruyter_pdf(u, doi):
    m = re.match(r"^(https?://[\w.\-]*degruyter(?:brill)?\.com)", u)
    if not m:
        return None
    d = re.search(r"/document/doi/(10\.[^?#]+?)/[a-z]+(?:[?#]|$)", u)
    d = d.group(1) if d else doi
    return m.group(1) + "/document/doi/" + d + "/pdf" if d and d.startswith("10.") else None


def meta(page, name):
    for tag in re.findall(r"<meta[^>]*>", page, re.I):
        n = re.search(r'\s(?:name|property)\s*=\s*["\']([^"\']+)', tag, re.I)
        if n and n.group(1).lower() == name:
            c = re.search(r'\scontent\s*=\s*["\']([^"\']*)', tag, re.I)
            if c and c.group(1):
                return html.unescape(c.group(1))
    return None


def candidates(page, page_url, doi):
    out = []
    listed = meta(page, "citation_pdf_url")
    if not listed:
        m = re.search(r'<link[^>]+application/pdf[^>]+href\s*=\s*["\']([^"\']+)', page, re.I)
        listed = html.unescape(m.group(1)) if m else None
    if listed:
        listed = urllib.parse.urljoin(page_url, listed)
    if brill_pdfs(page_url) or (listed and brill_pdfs(listed)):
        btn = re.search(r'href\s*=\s*["\']([^"\']*/downloadpdf/[^"\']*)', page)
        if btn:
            out.append(("Brill Download PDF button", urllib.parse.urljoin(page_url, html.unescape(btn.group(1)))))
        out += [("Brill full-text pattern", u) for u in brill_pdfs(page_url)]
        if listed:
            out += [("listed PDF (preview swapped for full text)", u) for u in (brill_pdfs(listed) if is_preview(listed) else [listed])]
    else:
        if listed:
            out.append(("PDF listed on the page", listed))
        dg = degruyter_pdf(page_url, doi)
        if dg:
            out.append(("De Gruyter Brill pattern", dg))
    seen, uniq = set(), []
    for label, u in out:
        if u not in seen and not is_preview(u):
            seen.add(u)
            uniq.append((label, u))
    return uniq


def try_pdf(label, url, referer, save):
    status, final, ctype, headers, body = get(url, "application/pdf,*/*", referer)
    print(f"   {label}: {url}\n      -> status {status}, {len(body):,} bytes, {ctype or 'no type'}, from {host(final)}")
    if is_bot_check(status, headers, len(body)):
        print("      -> BOT CHECK: only a real browser can open this")
        return "bot", url
    if is_preview(final):
        print("      -> Brill sent only its preview pages (it may not see Bowdoin's access)")
        return "fail", None
    if len(body) < 1000:
        print("      -> empty or too small")
        return "fail", None
    if b"%PDF" not in body[:1024]:
        print("      -> a web page, not a PDF (often a login page)")
        return "fail", None
    print("      -> a real PDF")
    if save:
        open(save, "wb").write(body)
        print(f"      -> saved as {save}")
    return "ok", url


def main():
    ap = argparse.ArgumentParser(description="Simulate the addon's Fetch PDF from this computer's network.")
    ap.add_argument("--doi")
    ap.add_argument("--url", help="a Bowdoin access (Alma) link or any article link")
    ap.add_argument("--save", metavar="FILE.pdf")
    a = ap.parse_args()
    if not a.doi and not a.url:
        sys.exit("Give --doi or --url.")
    doi = (a.doi or "").strip()
    start = a.url or ("https://doi.org/" + doi)
    print("Your public IP:", get("https://api.ipify.org", "text/plain")[4].decode(errors="replace"))
    print(f"\n1. Opening {start}")

    url, bot_url, ebsco_page = start, None, None
    for hop in range(1, 4):
        status, final, ctype, headers, body = get(url, "text/html,application/xhtml+xml,application/pdf,*/*")
        print(f"   hop {hop}: status {status}, {len(body):,} bytes, {ctype or 'no type'}\n          at {final}")
        if "application/pdf" in ctype.lower():
            r, _ = try_pdf("the link itself is a PDF", final, None, a.save)
            if r == "ok":
                return verdict("PDF fetched in the background")
            if r == "bot":
                bot_url = final
            break
        if is_bot_check(status, headers, len(body)):
            bot_url = degruyter_pdf(final, doi) or (brill_pdfs(final) or [None])[0] or final
            print("   -> BOT CHECK on the page")
            break
        page = body.decode("utf-8", errors="replace")
        cands = candidates(page, final, doi)
        if cands:
            print(f"\n2. PDF addresses to try ({len(cands)}):")
            for label, u in cands:
                r, got = try_pdf(label, u, final, a.save)
                if r == "ok":
                    return verdict("PDF fetched in the background")
                if r == "bot" and not bot_url:
                    bot_url = got
            break
        nxt = None
        m = re.search(r'http-equiv\s*=\s*["\']?refresh[^>]*content\s*=\s*["\'][^"\']*url\s*=\s*\'?([^"\'>]+)', page, re.I)
        if m:
            nxt = html.unescape(m.group(1))
        else:
            q = urllib.parse.parse_qs(urllib.parse.urlparse(final).query)
            inner = (q.get("url") or q.get("qurl") or [None])[0]
            if inner and inner.startswith("http"):
                nxt = inner
        if not nxt:
            if is_ebsco(final):
                ebsco_page = start
                print("   -> an EBSCO page: the PDF only appears after a click on PDF Full Text in EBSCO's viewer")
            else:
                print(f"   -> {host(final)} doesn't list a PDF on this page")
            break
        url = urllib.parse.urljoin(final, nxt)
        print(f"   -> redirect page, following to {url}")

    if bot_url:
        return verdict(f"Needs the browser: would offer Open in PDF Preview for the PDF itself\n   {bot_url}\n"
                       "   (in ILLiad the PDF Preview tab loads it and the addon keeps the PDF, no click)")
    if ebsco_page:
        return verdict(f"Needs the browser: would offer Open in PDF Preview for the EBSCO record\n   {ebsco_page}\n"
                       "   (in ILLiad: click PDF Full Text in that tab, and the addon keeps the PDF)")
    return verdict("Not fetched: download it by hand")


def verdict(text):
    print("\nWHAT THE ADDON WOULD DO: " + text)


if __name__ == "__main__":
    main()
