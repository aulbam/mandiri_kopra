import io
import re
from typing import List, Dict, Optional, Tuple

import pdfplumber
import pandas as pd


# =========================
# Regex & helpers
# =========================
MONTHS = {
    "Jan": "01", "Feb": "02", "Mar": "03", "Apr": "04",
    "May": "05", "Jun": "06", "Jul": "07", "Aug": "08",
    "Sep": "09", "Oct": "10", "Nov": "11", "Dec": "12"
}

DATE_LINE_ANY_RE = re.compile(r"^\s*(\d{1,2})\s+([A-Za-z]{3})\s+(\d{4}),\s*(.*)$")
TIME_AT_START_RE = re.compile(r"^\s*(\d{1,2}:\d{2}:\d{2})\b\s*(.*)$")

MONEY = r"-?\s*\d{1,3}(?:,\d{3})*\.\d{2}|\-?\s*\d+\.\d{2}"
MONEY_TOKEN_RE = re.compile(MONEY)
MONEY_ONLY_RE = re.compile(rf"^\s*{MONEY}\s*$")

TAIL_ENDS_WITH_MONEY_RE = re.compile(rf"^(?P<text>.*?)(?P<money>{MONEY})\s*$")

REF_TOKEN_RE = re.compile(r"^[A-Za-z0-9/_.-]{6,}$")
ONLY_DIGITS_RE = re.compile(r"^\d{6,}$")


def normalize_text(t: str) -> str:
    t = (t or "").replace("\u00a0", " ")
    return "\n".join([" ".join(line.split()) for line in t.splitlines()])


def is_noise(ln: str) -> bool:
    s = (ln or "").lower().strip()
    if s.startswith("account statement"):
        return True
    if s.startswith("account statement summary"):
        return True
    if s.startswith("for further questions, visit kopra"):
        return True
    if "posting date" in s and "remark" in s and "reference" in s and "debit" in s and "credit" in s:
        return True
    if s.startswith("created "):
        return True
    if s.startswith("page "):
        return True
    return False


def money_to_float(s: str) -> float:
    """
    '-' dianggap penanda debit, bukan negatif. Semua nominal disimpan POSITIF.
    """
    s = (s or "").strip().replace("\u00a0", " ")
    s = s.replace(" ", "").replace(",", "")
    s = s.replace("-", "")
    if s == "":
        return 0.0
    try:
        return float(s)
    except ValueError:
        s2 = re.sub(r"[^0-9\.]", "", s)
        return float(s2) if s2 else 0.0


def make_posting_datetime(dd: str, mon: str, yyyy: str, hhmmss: str) -> str:
    mm = MONTHS.get(mon, "01")
    dd2 = dd.zfill(2)
    if len(hhmmss.split(":")[0]) == 1:
        hhmmss = f"0{hhmmss}"
    return f"{yyyy}-{mm}-{dd2} {hhmmss}"


def extract_all_text_from_pdf_bytes(pdf_bytes: bytes, debug_log: List[str]) -> str:
    texts = []
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        if not pdf.pages:
            raise ValueError("PDF tidak memiliki halaman.")
        for i, page in enumerate(pdf.pages, start=1):
            t = normalize_text(page.extract_text() or "").strip()
            debug_log.append(f"[INFO] Page {i}: extracted chars = {len(t)}")
            if t:
                texts.append(t)

    combined = "\n".join(texts).strip()
    if not combined:
        raise ValueError("Tidak ada teks terambil. PDF kemungkinan scan gambar (butuh OCR).")
    return combined


def extract_ref_tokens(lines: List[str]) -> str:
    out = []
    seen = set()

    for ln in lines:
        for tok in (ln or "").split():
            tok = tok.strip()
            if not tok:
                continue

            if ONLY_DIGITS_RE.match(tok) or tok.startswith("20") or ("BMRI" in tok) or ("IDJA" in tok) or ("CENA" in tok):
                if tok not in seen:
                    seen.add(tok)
                    out.append(tok)
                continue

            if REF_TOKEN_RE.match(tok) and any(ch.isdigit() for ch in tok) and len(tok) >= 10:
                if tok not in seen:
                    seen.add(tok)
                    out.append(tok)

    return " ".join(out)


def parse_money_tail(line: str):
    """
    Ambil token uang dari baris. Tahan trailing text setelah balance.
    Return:
      - (prefix, debit, credit, balance) jika >=3 token
      - (prefix, None, credit, balance) jika =2 token
      - None jika <2 token
    """
    if not line:
        return None

    matches = list(MONEY_TOKEN_RE.finditer(line))
    if len(matches) >= 3:
        last3 = matches[-3:]
        prefix = line[: last3[0].start()].strip()
        debit = money_to_float(last3[0].group())
        credit = money_to_float(last3[1].group())
        balance = money_to_float(last3[2].group())
        return prefix, debit, credit, balance

    if len(matches) == 2:
        last2 = matches[-2:]
        prefix = line[: last2[0].start()].strip()
        credit = money_to_float(last2[0].group())
        balance = money_to_float(last2[1].group())
        return prefix, None, credit, balance

    return None


def find_money_block(lines: List[str], start_idx: int, stop_idx: int) -> Optional[Tuple[str, int, float, float, float]]:
    """
    Scan dalam satu blok transaksi (antara date line dan date line berikutnya).
    Menangani:
      - >=3 token uang dalam 1 baris
      - 2 token uang dalam 1 baris:
          * jika next line MONEY_ONLY => (debit,credit) + next(balance)
          * jika tidak => (credit,balance) debit=0 (caller bisa override)
      - debit split: MONEY_ONLY (debit) + baris next punya 2 token (credit,balance)
      - credit+balance split 2 baris MONEY_ONLY (debit handled elsewhere)
    """
    i = start_idx
    while i < stop_idx:
        ln = (lines[i] or "").strip()

        if ln == "-":
            i += 1
            continue

        parsed = parse_money_tail(ln)
        if parsed:
            prefix, debit, credit, balance = parsed

            if debit is not None:  # >=3 tokens
                return prefix, i, debit, credit, balance

            # exactly 2 tokens, check if next is balance-only
            if (i + 1) < stop_idx and MONEY_ONLY_RE.match((lines[i + 1] or "").strip()):
                ms = list(MONEY_TOKEN_RE.finditer(ln))
                if len(ms) == 2:
                    prefix2 = ln[: ms[0].start()].strip()
                    debit2 = money_to_float(ms[0].group())
                    credit2 = money_to_float(ms[1].group())
                    balance2 = money_to_float(lines[i + 1])
                    return prefix2, i, debit2, credit2, balance2

            # treat as credit+balance, debit=0
            return prefix, i, 0.0, credit, balance

        # debit-only line then credit+balance
        if MONEY_ONLY_RE.match(ln) and (i + 1) < stop_idx:
            next_ln = (lines[i + 1] or "").strip()
            parsed2 = parse_money_tail(next_ln)
            if parsed2:
                pfx2, d2, c2, b2 = parsed2
                if d2 is not None:
                    return pfx2, i + 1, d2, c2, b2
                debit = money_to_float(ln)
                return pfx2, i + 1, debit, c2, b2

        # credit-only then balance-only
        if MONEY_ONLY_RE.match(ln) and (i + 1) < stop_idx and MONEY_ONLY_RE.match((lines[i + 1] or "").strip()):
            credit = money_to_float(ln)
            balance = money_to_float(lines[i + 1])
            return "", i, 0.0, credit, balance

        i += 1

    return None


def parse_transactions(text: str, debug_log: List[str]) -> List[Dict]:
    raw_lines = [ln.strip() for ln in normalize_text(text).splitlines() if ln.strip()]
    lines = [ln for ln in raw_lines if not is_noise(ln)]

    rows: List[Dict] = []
    n = len(lines)
    i = 0

    while i < n:
        m_date = DATE_LINE_ANY_RE.match(lines[i])
        if not m_date:
            i += 1
            continue

        dd, mon, yyyy = m_date.group(1), m_date.group(2), m_date.group(3)
        date_tail = (m_date.group(4) or "").strip()

        # ref tokens before date
        pre_ref_lines = []
        if i - 2 >= 0:
            pre_ref_lines.append(lines[i - 2])
        if i - 1 >= 0:
            pre_ref_lines.append(lines[i - 1])

        # ===============================
        # FIX UTAMA:
        # Kalau date_tail sudah mengandung 2-3 token uang (contoh 10 Nov 2025 kasus Anda),
        # parse langsung dari date_tail tanpa jalur embedded debit.
        # ===============================
        tail_money = parse_money_tail(date_tail)
        if tail_money:
            tail_prefix, tail_debit, tail_credit, tail_balance = tail_money

            prefix = tail_prefix
            if tail_debit is not None:
                debit, credit, balance = tail_debit, tail_credit, tail_balance
            else:
                # rare: 2 tokens only in date_tail
                debit, credit, balance = 0.0, tail_credit, tail_balance

            # date_tail untuk remark cukup teksnya saja
            date_tail_text = tail_prefix

            # time line could be right after date line
            posting_time = "00:00:00"
            time_tail_before = ""
            j = i + 1
            if j < n:
                mt0 = TIME_AT_START_RE.match(lines[j])
                if mt0:
                    posting_time = mt0.group(1)
                    time_tail_before = (mt0.group(2) or "").strip()
                    j += 1

            # stop at next date
            stop = j
            while stop < n and not DATE_LINE_ANY_RE.match(lines[stop]):
                stop += 1

            cont_lines = []
            k = j
            while k < stop:
                cont_lines.append(lines[k])
                k += 1

            posting_dt = make_posting_datetime(dd, mon, yyyy, posting_time)

            remark_parts = []
            if date_tail_text:
                remark_parts.append(date_tail_text)
            if time_tail_before:
                remark_parts.append(time_tail_before)
            remark_parts.extend([x for x in cont_lines if x])
            remark = " ".join([p for p in remark_parts if p]).strip()

            ref_source = []
            ref_source.extend(pre_ref_lines)
            if prefix:
                ref_source.append(prefix)
            ref_source.extend(cont_lines[:6])
            reference_no = extract_ref_tokens(ref_source)

            rows.append({
                "Posting Date": posting_dt,
                "Remark": remark,
                "Reference No.": reference_no,
                "Debit": debit,
                "Credit": credit,
                "Balance": balance
            })

            i = stop
            continue

        # ===============================
        # Normal flow (time can be after date line)
        # ===============================
        posting_time = "00:00:00"
        time_tail_before_money = ""
        time_tail_after_money = ""

        j = i + 1
        if j < n:
            mt0 = TIME_AT_START_RE.match(lines[j])
            if mt0:
                posting_time = mt0.group(1)
                time_tail_before_money = (mt0.group(2) or "").strip()
                j += 1

        stop = j
        while stop < n and not DATE_LINE_ANY_RE.match(lines[stop]):
            stop += 1

        # embedded debit in date_tail (money only OR text+money at end)
        date_tail_debit: Optional[float] = None
        if date_tail:
            if MONEY_ONLY_RE.match(date_tail):
                date_tail_debit = money_to_float(date_tail)
                date_tail = ""
            else:
                mtail = TAIL_ENDS_WITH_MONEY_RE.match(date_tail)
                if mtail:
                    maybe_money = (mtail.group("money") or "").strip()
                    maybe_text = (mtail.group("text") or "").strip()
                    if maybe_money and re.search(r"\.\d{2}$", maybe_money):
                        date_tail_debit = money_to_float(maybe_money)
                        date_tail = maybe_text

        prefix = ""
        debit = credit = balance = 0.0
        money_line_idx: Optional[int] = None

        money_result = find_money_block(lines, j, stop)

        if date_tail_debit is not None:
            debit = date_tail_debit
            found_cb = False

            for kk in range(j, min(stop, j + 15)):
                parsed = parse_money_tail((lines[kk] or "").strip())
                if parsed and parsed[1] is None:
                    prefix = parsed[0]
                    credit = parsed[2]
                    balance = parsed[3]
                    money_line_idx = kk
                    found_cb = True
                    break

                if kk + 1 < stop and MONEY_ONLY_RE.match((lines[kk] or "").strip()) and MONEY_ONLY_RE.match((lines[kk + 1] or "").strip()):
                    prefix = ""
                    credit = money_to_float(lines[kk])
                    balance = money_to_float(lines[kk + 1])
                    money_line_idx = kk
                    found_cb = True
                    break

            if not found_cb:
                if money_result is not None:
                    prefix, money_line_idx, _, credit, balance = money_result
                else:
                    debug_log.append(f"[SKIP] Embedded debit but cannot find credit/balance near: {lines[i]}")
                    i = stop
                    continue
        else:
            if money_result is None:
                debug_log.append(f"[SKIP] Date found but no money block near: {lines[i]}")
                i = stop
                continue
            prefix, money_line_idx, debit, credit, balance = money_result

        assert money_line_idx is not None

        # remark lines before money line
        block_before_money: List[str] = []
        for t in lines[j:money_line_idx]:
            t = (t or "").strip()
            if not t or t == "-":
                continue
            if MONEY_ONLY_RE.match(t):
                continue
            block_before_money.append(t)

        # time after money (optional)
        k = money_line_idx + 1
        if posting_time == "00:00:00" and k < stop:
            mt1 = TIME_AT_START_RE.match(lines[k])
            if mt1:
                posting_time = mt1.group(1)
                time_tail_after_money = (mt1.group(2) or "").strip()
                k += 1

        cont_lines = []
        while k < stop:
            cont_lines.append(lines[k])
            k += 1

        posting_dt = make_posting_datetime(dd, mon, yyyy, posting_time)

        remark_parts = []
        if date_tail:
            remark_parts.append(date_tail)
        if time_tail_before_money:
            remark_parts.append(time_tail_before_money)
        if prefix:
            remark_parts.append(prefix)
        if time_tail_after_money:
            remark_parts.append(time_tail_after_money)

        remark_parts.extend(block_before_money)
        remark_parts.extend([x for x in cont_lines if x])
        remark = " ".join([p for p in remark_parts if p]).strip()

        ref_source_lines = []
        ref_source_lines.extend(pre_ref_lines)
        if prefix:
            ref_source_lines.append(prefix)
        ref_source_lines.extend(block_before_money[:6])
        if time_tail_before_money:
            ref_source_lines.append(time_tail_before_money)
        if time_tail_after_money:
            ref_source_lines.append(time_tail_after_money)
        reference_no = extract_ref_tokens(ref_source_lines)

        rows.append({
            "Posting Date": posting_dt,
            "Remark": remark,
            "Reference No.": reference_no,
            "Debit": debit,
            "Credit": credit,
            "Balance": balance
        })

        i = stop

    debug_log.append(f"[INFO] Parsed rows = {len(rows)}")
    return rows


def convert_pdf_bytes_to_excel_bytes(pdf_bytes: bytes) -> Tuple[bytes, str]:
    debug_log: List[str] = []
    text = extract_all_text_from_pdf_bytes(pdf_bytes, debug_log=debug_log)
    rows = parse_transactions(text, debug_log=debug_log)

    if not rows:
        raise ValueError("Tidak ada transaksi yang berhasil diparse.")

    df = pd.DataFrame(rows)

    out = io.BytesIO()
    with pd.ExcelWriter(out, engine="openpyxl") as writer:
        df.to_excel(writer, sheet_name="Sheet1", index=False)

    return out.getvalue(), "\n".join(debug_log)
