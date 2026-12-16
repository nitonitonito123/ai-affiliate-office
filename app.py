import time
import csv
import io
import re
from datetime import date, datetime

import streamlit as st
from database import (
    init_db,
    get_articles,
    get_tasks,
    add_task,
    update_task_status,
    add_article,
    update_article,
    delete_article,
    update_article_tracking,
    get_monthly_stats,
    upsert_monthly_stat,
    get_a8_monthly_stats,
    upsert_a8_monthly_stats,
)
from google import genai
from agents.team import STAFF
from agents.research import create_research_plan
from agents.rakuten import search_rakuten_items
from agents.quality import check_article_quality, revise_article


# --------------------------------
# ページ設定・初期化
# --------------------------------

st.set_page_config(
    page_title="AI Affiliate Office",
    page_icon="🤖",
    layout="wide",
)
init_db()

DEFAULT_SESSION = {
    "selected_rakuten_item": None,
    "article_revision": 0,
}
for key, value in DEFAULT_SESSION.items():
    if key not in st.session_state:
        st.session_state[key] = value


# --------------------------------
# A8.net 提携商品カタログ
# --------------------------------

A8_PRODUCTS = {
    "Re・De Hair Straightener": {
        "name": "Re・De Hair Straightener",
        "affiliate_url": "https://px.a8.net/svt/ejp?a8mat=4BGMKF+4LIIYA+4KJC+HZPWI&a8sns=note",
        "source_type": "A8.net",
    },
    "Re・De Suhada stick": {
        "name": "Re・De Suhada stick",
        "affiliate_url": "https://px.a8.net/svt/ejp?a8mat=4BGMKF+4LIIYA+4KJC+I0D1U&a8sns=note",
        "source_type": "A8.net",
    },
    "Re・De Hairdry+": {
        "name": "Re・De Hairdry+",
        "affiliate_url": "https://px.a8.net/svt/ejp?a8mat=4BGMKF+4LIIYA+4KJC+I0KRM&a8sns=note",
        "source_type": "A8.net",
    },
}


# --------------------------------
# 共通関数
# --------------------------------

AFFILIATE_BLOCK_START = "<!-- AFFILIATE_BLOCK_START -->"
AFFILIATE_BLOCK_END = "<!-- AFFILIATE_BLOCK_END -->"
PR_DISCLOSURE = "※本記事にはアフィリエイト広告が含まれています。"


def normalize_product_info(item):
    if not item:
        return None

    if isinstance(item, dict):
        return dict(item)

    if isinstance(item, str):
        import json
        try:
            parsed = json.loads(item)
            return parsed if isinstance(parsed, dict) else None
        except (TypeError, ValueError):
            return None

    return None


def get_product_source(item):
    if not item:
        return "商品情報なし"
    if item.get("is_demo"):
        return "デモ商品"
    return item.get("source_type", "手動登録")


def is_product_verified(item):
    item = normalize_product_info(item)
    if not item or item.get("is_demo", False):
        return False
    if item.get("verification_status") != "確認済み":
        return False
    if not item.get("verified_by_user", False):
        return False

    product_url = (item.get("url") or "").strip()
    affiliate_url = (item.get("affiliate_url") or "").strip()
    return bool(product_url and affiliate_url)


def insert_affiliate_link(article, item):
    if not article or not item:
        return article

    item = normalize_product_info(item)
    if not item:
        return article

    affiliate_url = (item.get("affiliate_url") or "").strip()
    product_name = (item.get("name") or "紹介商品").strip()
    if not affiliate_url:
        return article

    if AFFILIATE_BLOCK_START in article:
        article = article.split(AFFILIATE_BLOCK_START, 1)[0].rstrip()

    for old_heading in ("## 商品ページはこちら", "## 気になる方はこちら"):
        if old_heading in article:
            article = article.split(old_heading, 1)[0].rstrip()

    article = ensure_pr_disclosure(article)

    link_block = f"""{AFFILIATE_BLOCK_START}
## 気になる方はこちら

今回紹介した「{product_name}」の詳細は、以下の商品ページから確認できます。

[**{product_name}の詳細・購入はこちら**]({affiliate_url})

購入前に、商品ページで価格や仕様などの最新情報をご確認ください。

※本記事にはアフィリエイト広告が含まれています。
{AFFILIATE_BLOCK_END}"""
    return article.rstrip() + "\n\n" + link_block


def has_affiliate_link_block(article):
    return bool(
        article
        and AFFILIATE_BLOCK_START in article
        and AFFILIATE_BLOCK_END in article
    )


def extract_affiliate_block(article):
    if not article or AFFILIATE_BLOCK_START not in article:
        return ""
    tail = article.split(AFFILIATE_BLOCK_START, 1)[1]
    if AFFILIATE_BLOCK_END not in tail:
        return ""
    return AFFILIATE_BLOCK_START + tail.split(AFFILIATE_BLOCK_END, 1)[0] + AFFILIATE_BLOCK_END


def replace_saved_affiliate_url(article, item, new_url):
    """保存済み記事の広告リンクを、対象記事内だけで更新する。"""
    article = article or ""
    item = normalize_product_info(item) or {}
    new_url = (new_url or "").strip()
    if not new_url:
        raise ValueError("アフィリエイトURLを入力してください。")
    if not new_url.startswith(("https://", "http://")):
        raise ValueError("URLは https:// または http:// から入力してください。")

    item["affiliate_url"] = new_url
    product_name = (item.get("name") or "紹介商品").strip()

    # 新形式：広告ブロックの開始・終了マーカーがある場合
    if AFFILIATE_BLOCK_START in article and AFFILIATE_BLOCK_END in article:
        before, remainder = article.split(AFFILIATE_BLOCK_START, 1)
        block, after = remainder.split(AFFILIATE_BLOCK_END, 1)
        link_pattern = r"(\]\()([^)]*)(\))"
        if re.search(link_pattern, block):
            block = re.sub(
                link_pattern,
                lambda match: match.group(1) + new_url + match.group(3),
                block,
                count=1,
            )
        else:
            block = block.rstrip() + f"\n\n[**{product_name}の詳細・購入はこちら**]({new_url})\n"
        article = before + AFFILIATE_BLOCK_START + block + AFFILIATE_BLOCK_END + after
        return article, item

    # 旧形式：マーカーがない過去記事では、広告案内見出し以降のリンクだけを更新
    legacy_headings = ("## 気になる方はこちら", "## 商品ページはこちら")
    heading_positions = [article.find(h) for h in legacy_headings if article.find(h) >= 0]
    if heading_positions:
        section_start = min(heading_positions)
        before = article[:section_start]
        section = article[section_start:]
        link_pattern = r"(\]\()([^)]*)(\))"
        if re.search(link_pattern, section):
            section = re.sub(
                link_pattern,
                lambda match: match.group(1) + new_url + match.group(3),
                section,
                count=1,
            )
            article = before + section
        else:
            section = section.rstrip() + f"\n\n[**{product_name}の詳細・購入はこちら**]({new_url})\n"
            article = before + section
        return article, item

    # 広告ブロックがない場合は、既存本文を残して末尾に広告ブロックを追加
    article = insert_affiliate_link(article, item)
    return article, item


def ensure_pr_disclosure(article):
    if not article:
        return article
    if not any(
        word in article[:500]
        for word in ("PR", "広告", "アフィリエイト広告", "プロモーション")
    ):
        return PR_DISCLOSURE + "\n\n" + article.lstrip()
    return article


def get_article_title(body, fallback="無題の記事"):
    if not body:
        return fallback
    for line in body.splitlines():
        if line.strip():
            return line.lstrip("# ").strip()
    return fallback


def detect_article_type(body):
    if (
        AFFILIATE_BLOCK_START in (body or "")
        or "アフィリエイト広告" in (body or "")
        or "アフィリエイトリンク" in (body or "")
    ):
        return "アフィリエイト記事"
    return "一般記事"



def clear_generated_session():
    for key in (
        "generated_article",
        "generated_article_type",
        "generated_selected_item",
        "quality_result",
        "original_generated_article",
        "previous_quality_result",
        "generation_time",
        "quality_time",
        "revision_time",
        "auto_quality_revision_count",
        "auto_quality_approved",
    ):
        st.session_state.pop(key, None)


def clear_article_session(article_id):
    article_id = str(article_id)

    # 品質チェック関連
    clear_saved_quality_state(article_id)

    # 編集内容・公開管理関連
    session_keys = (
        f"saved_title_{article_id}",
        f"saved_body_{article_id}",
        f"tracking_url_{article_id}",
        f"tracking_status_{article_id}",
        f"tracking_date_{article_id}",
        f"tracking_click_{article_id}",
        f"tracking_commission_{article_id}",
    )

    for key in session_keys:
        st.session_state.pop(key, None)

    # 月別実績フォームの入力状態
    for key in list(st.session_state.keys()):
        if key.startswith((
            f"monthly_click_{article_id}_",
            f"monthly_commission_{article_id}_",
        )):
            st.session_state.pop(key, None)


    for key in (
        "generated_article",
        "generated_article_type",
        "generated_selected_item",
        "quality_result",
        "original_generated_article",
        "previous_quality_result",
        "generation_time",
        "quality_time",
        "revision_time",
        "auto_quality_revision_count",
        "auto_quality_approved",
    ):
        st.session_state.pop(key, None)
    st.session_state["article_revision"] = 0


def clear_saved_quality_state(article_id):
    for prefix in (
        "saved_quality_",
        "saved_quality_body_",
        "saved_quality_title_",
        "pending_saved_revision_",
        "saved_auto_revision_count_",
        "saved_auto_approved_",
        "saved_auto_result_",
    ):
        st.session_state.pop(f"{prefix}{article_id}", None)


def is_quality_approved(result):
    if not result:
        return False

    verdict_approved = any(
        "総合判定" in line
        and "公開推奨" in line
        and "修正後" not in line
        and "公開非推奨" not in line
        for line in result.splitlines()
    )
    if not verdict_approved:
        return False

    empty_markers = (
        "なし", "特になし", "該当なし", "問題なし", "検出されませんでした",
        "確認事項はありません", "該当する表現はありません",
    )

    lines = result.splitlines()
    target_sections = ("【根拠確認が必要な表現】", "【プログラムによる判定】")
    for section_name in target_sections:
        try:
            start = next(i for i, line in enumerate(lines) if section_name in line) + 1
        except StopIteration:
            continue

        section_lines = []
        for line in lines[start:]:
            if line.strip().startswith("【"):
                break
            if line.strip():
                section_lines.append(line.strip())

        section_text = " ".join(section_lines).strip()
        if not section_text:
            continue

        normalized = section_text.lstrip("・-＊* ").strip()
        if any(normalized.startswith(marker) for marker in empty_markers):
            continue

        return False

    return True


def safe_int(value):
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


# --------------------------------
# 月別実績の共通関数
# --------------------------------

def normalize_month(value):
    if isinstance(value, datetime):
        value = value.date()

    if isinstance(value, date):
        return value.replace(day=1)

    return date.fromisoformat(str(value)[:10]).replace(day=1)


def get_previous_month(month):
    month = normalize_month(month)

    if month.month == 1:
        return date(month.year - 1, 12, 1)

    return date(month.year, month.month - 1, 1)


def get_recent_months(base_month, count=6):
    months = []
    current = normalize_month(base_month)

    for _ in range(count):
        months.append(current)
        current = get_previous_month(current)

    return list(reversed(months))


def summarize_monthly_stats(stats, month):
    target_month = normalize_month(month).isoformat()

    matching = [
        item for item in stats
        if normalize_month(item.get("report_month")).isoformat() == target_month
    ]

    clicks = sum(safe_int(item.get("click_count")) for item in matching)
    commission = sum(safe_int(item.get("commission_yen")) for item in matching)

    return {
        "click_count": clicks,
        "commission_yen": commission,
        "article_count": len(matching),
    }


def summarize_a8_month(stats, month):
    target_month = normalize_month(month)

    matching = next(
        (
            item for item in stats
            if normalize_month(item.get("report_month")) == target_month
        ),
        None,
    )

    if not matching:
        return {
            "impression_count": 0,
            "click_count": 0,
            "occurrence_count": 0,
            "occurrence_amount": 0,
            "confirmed_count": 0,
            "confirmed_amount": 0,
            "cancelled_count": 0,
            "cancelled_amount": 0,
            "unconfirmed_count": 0,
            "unconfirmed_amount": 0,
        }

    numeric_fields = (
        "impression_count",
        "click_count",
        "occurrence_count",
        "occurrence_amount",
        "confirmed_count",
        "confirmed_amount",
        "cancelled_count",
        "cancelled_amount",
        "unconfirmed_count",
        "unconfirmed_amount",
    )

    return {
        field: safe_int(matching.get(field))
        for field in numeric_fields
    }


def calculate_monthly_change(current, previous):
    if previous == 0:
        if current == 0:
            return "±0.0%"
        return "前月実績なし"

    change = (current - previous) / previous * 100
    return f"{change:+.1f}%"


# --------------------------------
# A8.net CSV読み込み関数
# --------------------------------

def normalize_a8_header(value):
    value = str(value or "").replace("\ufeff", "").strip()
    value = re.sub(r"[\s　]+", "", value)
    value = value.replace("（", "(").replace("）", ")")
    return value.lower()


A8_COLUMN_ALIASES = {
    "年月": ["年月", "対象年月", "月", "集計年月"],
    "impression_count": [
        "imp数", "imp", "表示回数", "インプレッション数",
        "インプレッション", "impression",
    ],
    "click_count": ["click数", "click", "クリック数", "クリック"],
    "ctr": ["ctr", "クリック率"],
    "occurrence_count": ["発生件数", "発生数"],
    "occurrence_amount": ["発生金額", "発生報酬額", "発生報酬"],
    "cvr": ["cvr", "発生率", "コンバージョン率"],
    "epc": ["epc"],
    "confirmed_count": ["確定件数", "確定数"],
    "confirmed_amount": ["確定金額", "確定報酬額", "確定報酬"],
    "confirmed_rate": ["確定率", "確定割合"],
    "cancelled_count": ["キャンセル件数", "キャンセル数"],
    "cancelled_amount": ["キャンセル金額", "キャンセル報酬額"],
    "unconfirmed_count": ["未確定件数", "未確定数"],
    "unconfirmed_amount": ["未確定金額", "未確定報酬額"],
}


def parse_a8_month(value):
    if value is None:
        return None

    text = str(value).strip()
    if not text:
        return None

    text = text.replace("年", "/").replace("月", "")
    text = text.replace(".", "/").replace("-", "/")

    match = re.search(r"(\d{4})\s*/\s*(\d{1,2})", text)
    if match:
        year = int(match.group(1))
        month = int(match.group(2))
        if 1 <= month <= 12:
            return date(year, month, 1)

    match = re.search(r"(\d{4})(\d{2})", text)
    if match:
        year = int(match.group(1))
        month = int(match.group(2))
        if 1 <= month <= 12:
            return date(year, month, 1)

    try:
        parsed = datetime.strptime(text[:10], "%Y/%m/%d")
        return date(parsed.year, parsed.month, 1)
    except ValueError:
        return None


def parse_a8_number(value):
    if value is None:
        return 0

    text = str(value).strip()
    if not text or text in ("-", "－", "―", "ー", "—"):
        return 0

    text = (
        text.replace(",", "")
        .replace("円", "")
        .replace("¥", "")
        .replace("￥", "")
        .replace(" ", "")
        .replace("　", "")
    )

    try:
        return max(0, int(float(text)))
    except (TypeError, ValueError):
        return 0


def parse_a8_percentage(value):
    if value is None:
        return ""

    text = str(value).strip()
    if text in ("-", "－", "―", "ー", "—"):
        return ""

    return text


def parse_a8_csv(uploaded_file):
    raw_bytes = uploaded_file.getvalue()

    decoded_text = None

    for encoding in ("cp932", "utf-8-sig", "shift_jis", "utf-8"):
        try:
            decoded_text = raw_bytes.decode(encoding)
            break
        except UnicodeDecodeError:
            continue

    if decoded_text is None:
        raise ValueError("CSVファイルの文字コードを判定できませんでした。")

    sample = decoded_text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",\t;")
        reader = csv.reader(io.StringIO(decoded_text), dialect)
        rows = list(reader)
    except csv.Error:
        reader = csv.reader(io.StringIO(decoded_text))
        rows = list(reader)

    rows = [
        [str(cell).strip() for cell in row]
        for row in rows
        if any(str(cell).strip() for cell in row)
    ]

    if not rows:
        raise ValueError("CSVファイルにデータがありません。")

    header_index = None
    header_map = {}

    normalized_aliases = {
        key: {normalize_a8_header(alias) for alias in aliases}
        for key, aliases in A8_COLUMN_ALIASES.items()
    }

    for row_index, row in enumerate(rows[:10]):
        normalized_headers = [normalize_a8_header(cell) for cell in row]

        found = {}
        for column_key, aliases in normalized_aliases.items():
            for index, header in enumerate(normalized_headers):
                if header in aliases:
                    found[column_key] = index
                    break

        if "年月" in found and "click_count" in found:
            header_index = row_index
            header_map = found
            break

    if header_index is None:
        actual_headers = " / ".join(rows[0])
        raise ValueError(
            "CSVの見出し行を判定できませんでした。\n"
            f"読み取った先頭行：{actual_headers}"
        )

    required_columns = [
        "年月",
        "impression_count",
        "click_count",
        "ctr",
        "occurrence_count",
        "occurrence_amount",
        "cvr",
        "epc",
        "confirmed_count",
        "confirmed_amount",
        "confirmed_rate",
        "cancelled_count",
        "cancelled_amount",
        "unconfirmed_count",
        "unconfirmed_amount",
    ]

    missing_columns = [
        column for column in required_columns
        if column not in header_map
    ]

    if missing_columns:
        actual_headers = " / ".join(rows[header_index])
        raise ValueError(
            "CSVに必要な列が不足しています。\n"
            f"不足している列：{', '.join(missing_columns)}\n"
            f"読み取った見出し：{actual_headers}"
        )

    parsed_records = []

    for row in rows[header_index + 1:]:
        if len(row) <= max(header_map.values()):
            continue

        report_month = parse_a8_month(row[header_map["年月"]])
        if report_month is None:
            continue

        record = {
            "report_month": report_month.isoformat(),
            "impression_count": parse_a8_number(row[header_map["impression_count"]]),
            "click_count": parse_a8_number(row[header_map["click_count"]]),
            "ctr": parse_a8_percentage(row[header_map["ctr"]]),
            "occurrence_count": parse_a8_number(row[header_map["occurrence_count"]]),
            "occurrence_amount": parse_a8_number(row[header_map["occurrence_amount"]]),
            "cvr": parse_a8_percentage(row[header_map["cvr"]]),
            "epc": parse_a8_percentage(row[header_map["epc"]]),
            "confirmed_count": parse_a8_number(row[header_map["confirmed_count"]]),
            "confirmed_amount": parse_a8_number(row[header_map["confirmed_amount"]]),
            "confirmed_rate": parse_a8_percentage(row[header_map["confirmed_rate"]]),
            "cancelled_count": parse_a8_number(row[header_map["cancelled_count"]]),
            "cancelled_amount": parse_a8_number(row[header_map["cancelled_amount"]]),
            "unconfirmed_count": parse_a8_number(row[header_map["unconfirmed_count"]]),
            "unconfirmed_amount": parse_a8_number(row[header_map["unconfirmed_amount"]]),
        }

        parsed_records.append(record)

    if not parsed_records:
        raise ValueError(
            "年月を読み取れるデータ行がありませんでした。"
            "CSVの年月表記を確認してください。"
        )

    unique_records = {}
    for record in parsed_records:
        unique_records[record["report_month"]] = record

    return sorted(
        unique_records.values(),
        key=lambda item: item["report_month"],
    )


# --------------------------------
# 商品選択後のテーマ自動入力
# --------------------------------

if st.session_state.pop("apply_selected_item_to_topic", False):
    selected_item_for_topic = st.session_state.get("selected_rakuten_item")
    if selected_item_for_topic:
        st.session_state["topic_input"] = selected_item_for_topic.get("name", "")


# --------------------------------
# タイトル・スタッフ表示
# --------------------------------

st.title("🤖 AI Affiliate Office")
st.caption("6人のAIスタッフと運営するアフィリエイト事務所")
st.header("👥 AIスタッフ")

if isinstance(STAFF, dict):
    staff_items = list(STAFF.items())
else:
    staff_items = [
        (item.get("name", f"スタッフ{i + 1}"), item)
        if isinstance(item, dict)
        else (str(item), {})
        for i, item in enumerate(STAFF)
    ]

staff_names = [str(name) for name, _ in staff_items]
cols = st.columns(3)
for i, (name, info) in enumerate(staff_items):
    if isinstance(info, dict):
        description = (
            info.get("description")
            or info.get("role")
            or info.get("job")
            or "AIスタッフ"
        )
    else:
        description = str(info)
    with cols[i % 3]:
        st.info(f"**{name}**\n\n{description}")

st.divider()


# --------------------------------
# ダッシュボード
# --------------------------------

st.header("📊 ダッシュボード")

tasks = get_tasks()
articles = get_articles()

total_tasks = len(tasks)
completed_tasks = sum(1 for task in tasks if task.get("status") == "完了")
published_articles = [
    article for article in articles
    if article.get("publication_status") == "公開済み"
]
total_clicks = sum(safe_int(a.get("click_count")) for a in articles)
total_commission = sum(safe_int(a.get("commission_yen")) for a in articles)

col1, col2, col3 = st.columns(3)
col1.metric("登録タスク", total_tasks)
col2.metric("完了タスク", completed_tasks)
col3.metric("保存済み記事", len(articles))

col4, col5, col6 = st.columns(3)
col4.metric("公開済み記事", len(published_articles))
col5.metric("総クリック数", f"{total_clicks:,}")
col6.metric("累計報酬額", f"¥{total_commission:,}")

st.caption("上記の総クリック数・累計報酬額は、記事ごとの累計実績です。月別実績とは別に管理します。")

st.divider()


# --------------------------------
# 月別実績レポート（記事別）
# --------------------------------

st.header("📅 月別実績レポート")
st.caption(
    "ASPなどの実績画面で確認したクリック数・発生報酬額を、"
    "対象月と記事ごとに登録します。"
)

monthly_stats = get_monthly_stats()

selected_report_month = st.date_input(
    "集計する月",
    value=date.today().replace(day=1),
    key="monthly_report_month",
)
selected_report_month = normalize_month(selected_report_month)

monthly_article_options = {
    f"{article.get('title', '無題の記事')}（ID：{article['id']}）": article
    for article in articles
}

if monthly_article_options:
    selected_monthly_article_label = st.selectbox(
        "実績を登録する記事",
        list(monthly_article_options.keys()),
        key="monthly_article_selector",
    )
    selected_monthly_article = monthly_article_options[selected_monthly_article_label]
    selected_monthly_article_id = int(selected_monthly_article["id"])

    existing_monthly_stat = next(
        (
            item for item in monthly_stats
            if int(item.get("article_id", -1)) == selected_monthly_article_id
            and normalize_month(item.get("report_month")) == selected_report_month
        ),
        None,
    )

    existing_monthly_clicks = safe_int(
        existing_monthly_stat.get("click_count")
    ) if existing_monthly_stat else 0

    existing_monthly_commission = safe_int(
        existing_monthly_stat.get("commission_yen")
    ) if existing_monthly_stat else 0

    st.caption(
        f"対象記事：{selected_monthly_article.get('title', '無題の記事')} / "
        f"対象月：{selected_report_month.strftime('%Y年%m月')}"
    )

    with st.form("monthly_stats_form"):
        monthly_click_count = st.number_input(
            "この月のクリック数",
            min_value=0,
            value=existing_monthly_clicks,
            step=1,
            key=f"monthly_click_{selected_monthly_article_id}_{selected_report_month.isoformat()}",
        )

        monthly_commission_yen = st.number_input(
            "この月に発生した報酬額（円）",
            min_value=0,
            value=existing_monthly_commission,
            step=100,
            key=f"monthly_commission_{selected_monthly_article_id}_{selected_report_month.isoformat()}",
        )

        monthly_submit = st.form_submit_button(
            "💾 この月の実績を保存・更新",
            use_container_width=True,
        )

    if monthly_submit:
        try:
            upsert_monthly_stat(
                article_id=selected_monthly_article_id,
                report_month=selected_report_month,
                click_count=monthly_click_count,
                commission_yen=monthly_commission_yen,
            )
            st.success("月別実績を保存しました！")
            st.rerun()
        except Exception as e:
            st.error(f"月別実績の保存エラー：{e}")

else:
    st.info("記事がまだ登録されていません。先に記事を作成・保存してください。")


# --------------------------------
# 月別集計・前月比較（記事別）
# --------------------------------

st.subheader("📊 月別集計")

current_month_summary = summarize_monthly_stats(
    monthly_stats,
    selected_report_month,
)

previous_month = get_previous_month(selected_report_month)
previous_month_summary = summarize_monthly_stats(
    monthly_stats,
    previous_month,
)

current_clicks = current_month_summary["click_count"]
current_commission = current_month_summary["commission_yen"]

previous_clicks = previous_month_summary["click_count"]
previous_commission = previous_month_summary["commission_yen"]

metric1, metric2, metric3 = st.columns(3)
metric1.metric(
    f"{selected_report_month.strftime('%Y年%m月')}のクリック数",
    f"{current_clicks:,}",
    delta=f"{current_clicks - previous_clicks:+,}（前月比）",
)
metric2.metric(
    f"{selected_report_month.strftime('%Y年%m月')}の報酬額",
    f"¥{current_commission:,}",
    delta=f"¥{current_commission - previous_commission:+,}（前月比）",
)
metric3.metric(
    "実績登録記事数",
    f"{current_month_summary['article_count']}件",
)

monthly_goal = 50000
achievement_rate = current_commission / monthly_goal * 100

st.subheader("🎯 月5万円の収益目標")

goal_col1, goal_col2 = st.columns(2)
goal_col1.metric(
    "目標達成率",
    f"{achievement_rate:.1f}%",
)
goal_col2.metric(
    "目標までの残り",
    f"¥{max(0, monthly_goal - current_commission):,}",
)

st.progress(min(achievement_rate / 100, 1.0))

if current_commission >= monthly_goal:
    st.success("月5万円の目標を達成しています！")
else:
    st.info(
        f"現在の報酬額は¥{current_commission:,}です。"
        f"目標まであと¥{monthly_goal - current_commission:,}です。"
    )

st.caption(
    "月別実績は記事ごと・対象月ごとに登録した数値を集計しています。"
    "記事ごとの累計実績とは別のデータです。"
)


# --------------------------------
# 直近6か月の報酬推移（記事別）
# --------------------------------

st.subheader("📈 直近6か月の報酬推移")

recent_months = get_recent_months(selected_report_month, 6)

chart_month_labels = []
chart_commissions = []
chart_clicks = []

for month in recent_months:
    summary = summarize_monthly_stats(monthly_stats, month)
    chart_month_labels.append(month.strftime("%Y/%m"))
    chart_commissions.append(summary["commission_yen"])
    chart_clicks.append(summary["click_count"])

chart_data = {
    "月": chart_month_labels,
    "報酬額（円）": chart_commissions,
}

st.bar_chart(
    chart_data,
    x="月",
    y="報酬額（円）",
)

with st.expander("直近6か月の数値を確認する"):
    for index, month_label in enumerate(chart_month_labels):
        st.write(
            f"**{month_label}**："
            f"報酬 ¥{chart_commissions[index]:,} / "
            f"クリック {chart_clicks[index]:,}"
        )

st.divider()


# --------------------------------
# A8.net 月別レポート CSV取り込み
# --------------------------------

st.header("📊 A8.net 月別レポート")
st.caption(
    "A8.netからダウンロードした月別レポートCSVを取り込みます。"
    "このデータは記事別実績とは分けて保存します。"
)

st.info(
    "A8.net全体の月別集計データです。"
    "記事やプログラム単位に分割されたデータではないため、"
    "個別note記事の実績には割り当てません。"
)

a8_uploaded_file = st.file_uploader(
    "A8.netの月別レポートCSVを選択",
    type=["csv"],
    key="a8_monthly_csv_upload",
    help="A8.netからダウンロードした月別レポートCSVを選択してください。",
)

if a8_uploaded_file is not None:
    try:
        a8_preview_rows = parse_a8_csv(a8_uploaded_file)

        st.success(
            f"CSVを読み込みました。対象月：{len(a8_preview_rows)}か月"
        )
        st.caption(f"ファイル名：{a8_uploaded_file.name}")

        preview_display = []
        for item in a8_preview_rows:
            preview_display.append({
                "年月": normalize_month(item["report_month"]).strftime("%Y年%m月"),
                "imp数": item["impression_count"],
                "click数": item["click_count"],
                "CTR": item["ctr"],
                "発生件数": item["occurrence_count"],
                "発生金額": f"¥{item['occurrence_amount']:,}",
                "CVR": item["cvr"],
                "EPC": item["epc"],
                "確定件数": item["confirmed_count"],
                "確定金額": f"¥{item['confirmed_amount']:,}",
                "確定率": item["confirmed_rate"],
                "キャンセル件数": item["cancelled_count"],
                "キャンセル金額": f"¥{item['cancelled_amount']:,}",
                "未確定件数": item["unconfirmed_count"],
                "未確定金額": f"¥{item['unconfirmed_amount']:,}",
            })

        st.subheader("取り込み前のデータ確認")
        st.dataframe(
            preview_display,
            use_container_width=True,
            hide_index=True,
        )

        total_a8_clicks = sum(
            item["click_count"] for item in a8_preview_rows
        )
        total_a8_occurrence = sum(
            item["occurrence_amount"] for item in a8_preview_rows
        )
        total_a8_confirmed = sum(
            item["confirmed_amount"] for item in a8_preview_rows
        )

        preview_col1, preview_col2, preview_col3 = st.columns(3)
        preview_col1.metric("CSV内クリック数合計", f"{total_a8_clicks:,}")
        preview_col2.metric("発生金額合計", f"¥{total_a8_occurrence:,}")
        preview_col3.metric("確定金額合計", f"¥{total_a8_confirmed:,}")

        st.warning(
            "保存すると、同じ年月のデータはCSVの内容で上書きされます。"
            "同じCSVを再度取り込んでも二重計上されません。"
        )

        if st.button(
            "💾 このCSVデータをA8.net月別実績に保存",
            key="save_a8_monthly_csv",
            use_container_width=True,
        ):
            try:
                upsert_a8_monthly_stats(
                    a8_preview_rows,
                    source_filename=a8_uploaded_file.name,
                )
                st.success(
                    f"{len(a8_preview_rows)}か月分のA8.net実績を保存しました！"
                )
                st.rerun()
            except Exception as e:
                st.error(f"A8.net実績の保存エラー：{e}")

    except Exception as e:
        st.error(f"CSV読み込みエラー：{e}")
        st.caption(
            "A8.netからダウンロードした月別レポートCSVかどうか、"
            "ファイルの内容と見出し行を確認してください。"
        )


# --------------------------------
# A8.net 保存済み月別実績・分析
# --------------------------------

st.subheader("📈 A8.net 保存済み月別実績")

try:
    a8_saved_stats = get_a8_monthly_stats()

    if a8_saved_stats:
        a8_saved_stats = sorted(
            a8_saved_stats,
            key=lambda item: normalize_month(item.get("report_month")),
        )

        a8_month_options = [
            normalize_month(item.get("report_month"))
            for item in a8_saved_stats
        ]

        selected_a8_month = st.selectbox(
            "分析するA8.netの対象月",
            a8_month_options,
            index=len(a8_month_options) - 1,
            format_func=lambda value: value.strftime("%Y年%m月"),
            key="selected_a8_report_month",
        )

        selected_a8_record = next(
            (
                item for item in a8_saved_stats
                if normalize_month(item.get("report_month")) == selected_a8_month
            ),
            None,
        )

        current_a8 = summarize_a8_month(a8_saved_stats, selected_a8_month)
        previous_a8_month = get_previous_month(selected_a8_month)
        previous_a8 = summarize_a8_month(a8_saved_stats, previous_a8_month)

        st.caption(
            f"対象月：{selected_a8_month.strftime('%Y年%m月')} / "
            f"前月：{previous_a8_month.strftime('%Y年%m月')}"
        )

        if selected_a8_record:
            st.caption(
                f"更新元：{selected_a8_record.get('source_filename') or '未記録'}"
            )

        # 今月の主要実績
        st.markdown("#### 今月のA8.net実績")

        a8_col1, a8_col2, a8_col3 = st.columns(3)
        a8_col1.metric(
            "クリック数",
            f"{current_a8['click_count']:,}",
        )
        a8_col2.metric(
            "発生金額",
            f"¥{current_a8['occurrence_amount']:,}",
        )
        a8_col3.metric(
            "確定金額",
            f"¥{current_a8['confirmed_amount']:,}",
        )

        a8_col4, a8_col5, a8_col6 = st.columns(3)
        a8_col4.metric(
            "発生件数",
            f"{current_a8['occurrence_count']:,}件",
        )
        a8_col5.metric(
            "確定件数",
            f"{current_a8['confirmed_count']:,}件",
        )
        a8_col6.metric(
            "未確定件数",
            f"{current_a8['unconfirmed_count']:,}件",
        )

        # 前月比較
        st.divider()
        st.markdown("#### 🔁 前月との比較")

        comparison_col1, comparison_col2, comparison_col3 = st.columns(3)

        comparison_col1.metric(
            "クリック数",
            f"{current_a8['click_count']:,}",
            delta=calculate_monthly_change(
                current_a8["click_count"],
                previous_a8["click_count"],
            ),
            help=f"前月のクリック数：{previous_a8['click_count']:,}",
        )

        comparison_col2.metric(
            "発生金額",
            f"¥{current_a8['occurrence_amount']:,}",
            delta=calculate_monthly_change(
                current_a8["occurrence_amount"],
                previous_a8["occurrence_amount"],
            ),
            help=f"前月の発生金額：¥{previous_a8['occurrence_amount']:,}",
        )

        comparison_col3.metric(
            "確定金額",
            f"¥{current_a8['confirmed_amount']:,}",
            delta=calculate_monthly_change(
                current_a8["confirmed_amount"],
                previous_a8["confirmed_amount"],
            ),
            help=f"前月の確定金額：¥{previous_a8['confirmed_amount']:,}",
        )

        st.caption(
            "前月実績が0の場合、増減率は計算できないため「前月実績なし」と表示します。"
        )

        # 月5万円目標
        st.divider()
        st.markdown("#### 🎯 A8.net 月5万円の収益目標")

        a8_monthly_goal = 50000
        a8_confirmed_amount = current_a8["confirmed_amount"]
        a8_goal_rate = a8_confirmed_amount / a8_monthly_goal * 100
        a8_remaining = max(0, a8_monthly_goal - a8_confirmed_amount)

        goal_col1, goal_col2, goal_col3 = st.columns(3)

        goal_col1.metric(
            "確定報酬",
            f"¥{a8_confirmed_amount:,}",
        )
        goal_col2.metric(
            "目標達成率",
            f"{a8_goal_rate:.1f}%",
        )
        goal_col3.metric(
            "目標までの残り",
            f"¥{a8_remaining:,}",
        )

        st.progress(min(a8_goal_rate / 100, 1.0))

        if a8_confirmed_amount >= a8_monthly_goal:
            st.success("A8.netの確定報酬で月5万円の目標を達成しています！")
        else:
            st.info(
                f"確定報酬は現在¥{a8_confirmed_amount:,}です。"
                f"月5万円まであと¥{a8_remaining:,}です。"
            )

        st.caption(
            "目標達成率は確定金額を基準にしています。"
            "発生金額・未確定金額は、広告主による承認前のため含めていません。"
        )

        # 直近6か月の推移
        st.divider()
        st.markdown("#### 📊 A8.net 直近6か月の推移")

        a8_recent_months = get_recent_months(selected_a8_month, 6)

        a8_chart_rows = []
        for month in a8_recent_months:
            summary = summarize_a8_month(a8_saved_stats, month)
            a8_chart_rows.append({
                "月": month.strftime("%Y/%m"),
                "クリック数": summary["click_count"],
                "発生金額": summary["occurrence_amount"],
                "確定金額": summary["confirmed_amount"],
            })

        a8_click_chart = {
            "月": [item["月"] for item in a8_chart_rows],
            "クリック数": [item["クリック数"] for item in a8_chart_rows],
        }

        st.markdown("**クリック数の推移**")
        st.line_chart(
            a8_click_chart,
            x="月",
            y="クリック数",
        )

        a8_revenue_chart = {
            "月": [item["月"] for item in a8_chart_rows],
            "発生金額": [item["発生金額"] for item in a8_chart_rows],
            "確定金額": [item["確定金額"] for item in a8_chart_rows],
        }

        st.markdown("**発生金額・確定金額の推移**")
        st.bar_chart(
            a8_revenue_chart,
            x="月",
            y=["発生金額", "確定金額"],
        )

        with st.expander("直近6か月の数値を確認する"):
            for item in a8_chart_rows:
                st.write(
                    f"**{item['月']}**："
                    f"クリック {item['クリック数']:,} / "
                    f"発生 ¥{item['発生金額']:,} / "
                    f"確定 ¥{item['確定金額']:,}"
                )
        st.divider()
        st.markdown("#### 📋 A8.net 月別実績一覧")

        a8_table_rows = []
        for item in a8_saved_stats:
            a8_table_rows.append({
                "年月": normalize_month(item.get("report_month")).strftime("%Y年%m月"),
                "imp数": safe_int(item.get("impression_count")),
                "click数": safe_int(item.get("click_count")),
                "CTR": item.get("ctr") or "",
                "発生件数": safe_int(item.get("occurrence_count")),
                "発生金額": f"¥{safe_int(item.get('occurrence_amount')):,}",
                "確定件数": safe_int(item.get("confirmed_count")),
                "確定金額": f"¥{safe_int(item.get('confirmed_amount')):,}",
                "確定率": item.get("confirmed_rate") or "",
                "キャンセル件数": safe_int(item.get("cancelled_count")),
                "未確定件数": safe_int(item.get("unconfirmed_count")),
                "未確定金額": f"¥{safe_int(item.get('unconfirmed_amount')):,}",
            })

        st.dataframe(
            a8_table_rows,
            use_container_width=True,
            hide_index=True,
        )

        st.caption(
            "発生金額は成果発生時点の金額、確定金額は広告主側で承認された金額です。"
            "未確定分やキャンセル分があるため、両者は一致しない場合があります。"
        )

    else:
        st.info(
            "A8.netの月別実績はまだ登録されていません。"
            "上のCSV取り込み欄から登録してください。"
        )

except Exception as e:
    st.error(f"A8.net月別実績の取得エラー：{e}")


st.divider()


# --------------------------------
# タスク管理
# --------------------------------

st.header("📝 タスク管理")
st.subheader("新しいタスクを登録")

with st.form("task_form"):
    task_title = st.text_input("タスク名")
    task_staff = st.selectbox("担当スタッフ", staff_names)
    task_details = st.text_area("タスクの詳細")
    task_priority = st.selectbox("優先度", ["高", "中", "低"], index=1)
    task_submit = st.form_submit_button("タスクを登録", use_container_width=True)

if task_submit:
    if task_title.strip():
        add_task(task_title.strip(), task_staff, task_details.strip(), task_priority)
        st.success("タスクを登録しました！")
        st.rerun()
    else:
        st.warning("タスク名を入力してください。")

st.subheader("📋 登録済みタスク")
tasks = get_tasks()
if tasks:
    for task in tasks:
        with st.expander(task["title"]):
            st.write(f"担当：{task.get('staff', '')}")
            st.write(f"優先度：{task.get('priority', '')}")
            if task.get("details"):
                st.write(f"詳細：{task['details']}")
            status_options = ["未着手", "進行中", "完了"]
            current_status = task.get("status", "未着手")
            if current_status not in status_options:
                current_status = "未着手"
            new_status = st.selectbox(
                "進捗状況",
                status_options,
                index=status_options.index(current_status),
                key=f"task_status_{task['id']}",
            )
            if new_status != task.get("status"):
                update_task_status(task["id"], new_status)
                st.rerun()
else:
    st.info("まだタスクは登録されていません。")

st.divider()


# --------------------------------
# AI記事生成・記事種類
# --------------------------------

st.header("✍️ AI記事生成")
st.caption("ボボが記事の下書きを作成します。")

article_type = st.radio(
    "記事の種類",
    ["一般記事", "アフィリエイト記事"],
    horizontal=True,
    key="article_type",
)

if article_type == "一般記事":
    st.info("📘 一般記事：節約・暮らし・知識など、読者に役立つ情報を中心に作成します。")
else:
    st.info("🛒 アフィリエイト記事：商品情報をもとに、特徴・メリット・注意点を紹介します。")

topic = st.text_input(
    "記事のテーマ",
    placeholder="例：初心者におすすめの節約方法",
    key="topic_input",
)


# --------------------------------
# 選択中の商品表示・確認
# --------------------------------

selected_item = normalize_product_info(st.session_state.get("selected_rakuten_item"))

if selected_item:
    st.subheader("🛒 選択中の商品")
    st.write(f"商品名：{selected_item.get('name', '未取得')}")
    st.write(f"商品情報の取得元：{get_product_source(selected_item)}")

    if selected_item.get("is_demo"):
        st.error("この商品はテスト用データです。記事作成・保存には使用できません。")
    elif is_product_verified(selected_item):
        st.success("商品情報：確認済み")
        st.caption("商品ページURL・アフィリエイトURL・ユーザー確認が揃っています。")
    else:
        st.warning("商品情報：未確認、または必要な情報が不足しています。")
        product_url = (selected_item.get("url") or "").strip()
        affiliate_url = (selected_item.get("affiliate_url") or "").strip()

        if product_url:
            st.link_button("通常の商品ページを開いて確認する", product_url, use_container_width=True)
        else:
            st.error("通常の商品ページURLが登録されていません。")

        if affiliate_url:
            st.link_button("アフィリエイトURLを開いて確認する", affiliate_url, use_container_width=True)
        else:
            st.error("アフィリエイトURLが登録されていません。")

        with st.form("verify_selected_product_form"):
            confirm_product = st.checkbox(
                "商品名・価格・販売ショップ・商品ページが一致していることを確認しました。"
            )
            verify_submit = st.form_submit_button(
                "✅ 商品情報を確認済みにする",
                use_container_width=True,
            )

        if verify_submit:
            if not product_url:
                st.error("商品ページURLがないため確認済みにできません。")
            elif not affiliate_url:
                st.error("アフィリエイトURLがないため確認済みにできません。")
            elif not confirm_product:
                st.warning("商品情報を確認したことをチェックしてください。")
            else:
                selected_item["verification_status"] = "確認済み"
                selected_item["verified_by_user"] = True
                st.session_state["selected_rakuten_item"] = selected_item
                st.success("商品情報を確認済みにしました！")
                st.rerun()

    if st.button("選択した商品を解除する", key="remove_selected_product"):
        st.session_state["selected_rakuten_item"] = None
        st.rerun()


# --------------------------------
# A8.net 提携商品選択
# --------------------------------

st.subheader("🎯 A8.net 提携商品")
st.caption("A8商品を使用する場合だけ選択してください。選択しなくても一般記事は通常どおり作成できます。")

a8_product_options = ["選択しない"] + list(A8_PRODUCTS.keys())

a8_product_name = st.selectbox(
    "紹介するA8商品を選択",
    a8_product_options,
    index=0,
    key="a8_product_select",
)

if a8_product_name != "選択しない":
    a8_product = A8_PRODUCTS[a8_product_name]

    st.write(f"選択商品：**{a8_product['name']}**")
    st.link_button(
        "🔗 アフィリエイトリンクを確認",
        a8_product["affiliate_url"],
        use_container_width=True,
    )

    with st.form("a8_product_register_form"):
        a8_official_url = st.text_input(
            "公式・通常の商品ページURL",
            placeholder="商品の公式ページURLを入力してください",
            help="アフィリエイトURLではなく、商品そのものを確認できるページを入力してください。",
        )
        a8_price = st.number_input(
            "現在の商品価格（円）",
            min_value=0,
            value=0,
            step=500,
        )
        a8_shop = st.text_input(
            "販売ショップ名",
            value="Re・De公式ショップ",
        )
        a8_register = st.form_submit_button(
            "📦 このA8商品を記事作成に設定",
            use_container_width=True,
        )

    if a8_register:
        if not a8_official_url.strip():
            st.warning("商品ページURLを入力してください。")
        else:
            st.session_state["selected_rakuten_item"] = {
                "name": a8_product["name"],
                "price": a8_price if a8_price > 0 else "未確認",
                "shop_name": a8_shop.strip() or "未確認",
                "review_average": "未確認",
                "review_count": "未確認",
                "affiliate_url": a8_product["affiliate_url"],
                "url": a8_official_url.strip(),
                "image": "",
                "is_demo": False,
                "source_type": a8_product["source_type"],
                "verification_status": "未確認",
                "verified_by_user": False,
            }
            st.session_state["apply_selected_item_to_topic"] = True
            st.success(f"{a8_product['name']}を記事作成に設定しました！")
            st.rerun()


# --------------------------------
# 手動商品登録
# --------------------------------

st.subheader("📝 商品情報の手動登録")
st.caption("楽天APIが利用できない場合も、商品情報を入力して紹介記事を作成できます。登録直後は未確認です。")

with st.form("manual_product_form"):
    manual_name = st.text_input("商品名", placeholder="例：ワイヤレスイヤホン")
    manual_price = st.number_input("販売価格（円）", min_value=0, value=0, step=100)
    manual_shop = st.text_input("販売ショップ", placeholder="例：〇〇ショップ")
    manual_review = st.number_input("商品評価（未確認の場合は0）", min_value=0.0, max_value=5.0, value=0.0, step=0.1)
    manual_review_count = st.number_input("口コミ件数（未確認の場合は0）", min_value=0, value=0, step=1)
    manual_url = st.text_input("商品ページURL", placeholder="https://...")
    manual_affiliate_url = st.text_input(
        "アフィリエイトURL",
        placeholder="https://...",
        help="ASPなどで発行したアフィリエイト専用URLを入力します。",
    )
    manual_submit = st.form_submit_button("📦 この商品を記事作成に設定する", use_container_width=True)

if manual_submit:
    if not manual_name.strip():
        st.warning("商品名を入力してください。")
    elif not manual_url.strip():
        st.warning("商品ページURLを入力してください。")
    elif not manual_affiliate_url.strip():
        st.warning("アフィリエイトURLを入力してください。")
    else:
        st.session_state["selected_rakuten_item"] = {
            "name": manual_name.strip(),
            "price": manual_price if manual_price > 0 else "未確認",
            "shop_name": manual_shop.strip() or "未確認",
            "review_average": manual_review if manual_review > 0 else "未確認",
            "review_count": manual_review_count if manual_review_count > 0 else "未確認",
            "affiliate_url": manual_affiliate_url.strip(),
            "url": manual_url.strip(),
            "image": "",
            "is_demo": False,
            "source_type": "手動登録",
            "verification_status": "未確認",
            "verified_by_user": False,
        }
        st.session_state["apply_selected_item_to_topic"] = True
        st.success("商品情報を記事作成に設定しました！")
        st.rerun()


# --------------------------------
# 記事ジャンル・文字数
# --------------------------------

genre = st.selectbox(
    "記事ジャンル",
    ["商品紹介", "節約・お金", "生活・暮らし", "美容・健康", "趣味・エンタメ", "その他"],
)
length = st.selectbox(
    "記事の長さ",
    ["短め（約1,000文字）", "標準（約2,000文字）", "長め（約3,000文字）"],
    index=1,
)


# --------------------------------
# ボボの記事生成
# --------------------------------


if st.button("🤖 ボボに記事を作成させる", use_container_width=True):
    selected_item = normalize_product_info(
        st.session_state.get("selected_rakuten_item")
    )

    if not topic.strip():
        st.warning("記事のテーマを入力してください。")

    elif article_type == "アフィリエイト記事" and not selected_item:
        st.warning(
            "アフィリエイト記事を作成するには、先に紹介する商品を選択してください。"
        )

    elif article_type == "アフィリエイト記事" and selected_item.get("is_demo"):
        st.error("テスト用商品では記事を生成できません。")

    elif article_type == "アフィリエイト記事" and not is_product_verified(selected_item):
        st.warning(
            "商品情報が未確認、またはURLが不足しています。商品ページとアフィリエイトURLを確認してください。"
        )

    else:
        api_key = st.secrets.get("GEMINI_API_KEY", "")

        if not api_key:
            st.error("Gemini APIキーが設定されていません。")

        else:
            try:
                start_time = time.perf_counter()

                with st.spinner("ボボが記事を執筆しています..."):
                    client = genai.Client(api_key=api_key)

                    # --------------------------------
                    # 商品情報・執筆ルールの設定
                    # --------------------------------

                    if article_type == "アフィリエイト記事":
                        product_details = f"""
【紹介する商品情報】
商品名：{selected_item.get("name", "未取得")}
価格：{selected_item.get("price", "未取得")}
ショップ：{selected_item.get("shop_name", "未取得")}
評価：{selected_item.get("review_average", "未取得")}
口コミ件数：{selected_item.get("review_count", "未確認")}
"""

                        article_rules = """
【アフィリエイト記事の執筆条件】
・商品を購入検討している読者に役立つ内容にする。
・商品の特徴を分かりやすく説明する。
・メリットだけでなく注意点やデメリットも書く。
・どのような人に向いているか説明する。
・購入前に確認すべきポイントを伝える。
・実際に使用していない商品について体験談を作らない。
・提供されていない機能や性能を捏造しない。
・商品情報に明記されていない「話題」「注目」「人気」「売れ筋」「高評価」などの評判・人気表現を使わない。
・商品情報に根拠がない場合、「髪への負担を軽減」「摩擦を抑える」「キューティクルを守る」「水分・うるおいを保つ」「短時間で加熱」「時短になる」「軽量」「疲れにくい」などの性能・効果を断定しない。
・プレートの滑りやすさ、素材、温度到達時間、仕上がり、耐久性なども、提供された商品情報に明記されている場合だけ記載する。
・確認できない特徴は推測で補わず、購入前に公式商品ページで確認するよう案内する。
・未確認の価格、口コミ、評価を断定しない。
・商品URLやアフィリエイトURLを記事本文に書かない。
・Markdown形式の商品リンクを作成しない。
・商品ページへの誘導文や購入ボタンを作成しない。
・広告表示やアフィリエイト表記を自分で追加しない。
・商品紹介ブロックと広告表示はシステム側で自動挿入する。
・自己紹介や挨拶、AI名、ライター名を書かない。
・記事タイトルから始める。
"""

                        article_structure = """
【記事構成】
1. 読者の悩みや疑問
2. 商品の概要
3. 商品の特徴
4. メリット
5. 注意点・デメリット
6. 向いている人
7. 購入前の確認ポイント
8. まとめ
"""

                    else:
                        product_details = """
【商品情報】
この記事は一般記事です。商品情報や商品URLを使用する必要はありません。
選択中の商品があっても、商品紹介は行わないでください。
"""

                        article_rules = """
【一般記事の執筆条件】
・読者の悩みや疑問を解決する内容にする。
・正確で実用的な情報を提供する。
・具体例や実践方法を入れる。
・初心者にも分かりやすく説明する。
・メリットだけでなく注意点も説明する。
・根拠のない断定や誇張表現を避ける。
・未確認情報を事実として書かない。
・商品紹介や購入への誘導を無理に入れない。
・読者が記事を読んだ後に行動できる内容にする。
・自己紹介や挨拶、AI名、ライター名を書かない。
・記事タイトルから始める。
"""

                        article_structure = """
【記事構成】
1. 読者の悩みや疑問
2. テーマの概要
3. 知っておきたい重要なポイント
4. 具体例
5. 実践方法
6. 注意点
7. まとめ
"""

                    # --------------------------------
                    # 記事生成プロンプト
                    # --------------------------------

                    prompt = f"""
あなたはプロのWebライターです。
noteに掲載する完成度の高い記事を作成してください。

【記事の種類】{article_type}
【テーマ】{topic}
【ジャンル】{genre}
【文字数】{length}

{product_details}
{article_rules}

【共通執筆条件】
・自然で読みやすい日本語にする。
・タイトルと見出しを付ける。
・読者の悩みや疑問から始める。
・具体例を入れる。
・最後にまとめを入れる。
・そのままnoteに掲載できる形式にする。
・内容の水増しをしない。
・事実と意見を区別する。
・前置き、挨拶、自己紹介、執筆者コメントは出力しない。
・完成した記事本文だけを出力する。

{article_structure}

完成した記事だけを出力してください。
"""

                    # --------------------------------
                    # Gemini記事生成
                    # --------------------------------

                    generation_config = genai.types.GenerateContentConfig(
                        max_output_tokens=6000
                    )

                    try:
                        response = client.models.generate_content(
                            model="gemini-3.5-flash-lite",
                            contents=prompt,
                            config=generation_config,
                        )

                        used_model = "gemini-3.5-flash-lite"

                    except Exception as e:
                        error_text = str(e)

                        if any(
                            code in error_text
                            for code in (
                                "503",
                                "UNAVAILABLE",
                                "404",
                                "NOT_FOUND",
                            )
                        ):
                            st.warning(
                                "軽量モデルが利用できないため、予備モデルに切り替えます..."
                            )

                            response = client.models.generate_content(
                                model="gemini-3.8-flash",
                                contents=prompt,
                                config=generation_config,
                            )

                            used_model = "gemini-3.8-flash"

                        else:
                            raise

                    # --------------------------------
                    # 生成結果の取得
                    # --------------------------------

                    generated_text = response.text or ""

                    if not generated_text.strip():
                        st.error("記事を生成できませんでした。")

                    else:
                        # --------------------------------
                        # アフィリエイトリンク挿入
                        # --------------------------------

                        if article_type == "アフィリエイト記事":
                            generated_text = insert_affiliate_link(
                                generated_text.strip(),
                                selected_item,
                            )

                            if not has_affiliate_link_block(generated_text):
                                st.error(
                                    "記事は生成されましたが、アフィリエイトリンクを挿入できませんでした。"
                                )
                                st.stop()

                        # --------------------------------
                        # 生成結果の保存
                        # --------------------------------

                        elapsed = time.perf_counter() - start_time

                        st.session_state["generated_article"] = generated_text

                        st.session_state["generated_article_type"] = article_type

                        st.session_state["generated_selected_item"] = (
                            dict(selected_item)
                            if article_type == "アフィリエイト記事"
                            else None
                        )

                        # 記事生成ごとに表示欄の番号を更新
                        st.session_state["generated_article_version"] = (
                            st.session_state.get(
                                "generated_article_version", 0
                            ) + 1
                        )

                        st.session_state["article_revision"] = 0
                        st.session_state["generation_time"] = elapsed
                        st.session_state["generation_model"] = used_model

                        # --------------------------------
                        # 前回の品質チェック情報をリセット
                        # --------------------------------

                        for key in (
                            "quality_result",
                            "original_generated_article",
                            "previous_quality_result",
                            "quality_time",
                            "revision_time",
                            "auto_quality_revision_count",
                            "auto_quality_approved",
                        ):
                            st.session_state.pop(key, None)

                        st.success(
                            f"記事が完成しました！ 処理時間：{elapsed:.1f}秒"
                        )

            except Exception as e:
                st.error(f"記事生成エラー：{e}")



# --------------------------------
# 生成時間表示
# --------------------------------

if st.session_state.get("generation_time") is not None:
    st.metric("記事生成時間", f"{st.session_state['generation_time']:.1f}秒")
    st.caption(f"使用モデル：{st.session_state.get('generation_model', '未確認')}")


# --------------------------------
# グミの品質チェック
# --------------------------------

st.divider()
st.subheader("📋 グミの品質チェック")
st.caption("記事の種類に合わせて公開前の品質を確認します。")

if st.session_state.get("generated_article"):
    generated_article_type = st.session_state.get("generated_article_type", "一般記事")
    st.caption(f"チェック対象：{generated_article_type}")

    if st.button("🔍 グミに品質チェックさせる", use_container_width=True):
        try:
            start_time = time.perf_counter()
            with st.spinner("グミが記事を確認しています..."):
                selected_item = normalize_product_info(st.session_state.get("generated_selected_item"))
                article_text = st.session_state["generated_article"]
                quality_result = check_article_quality(
                    title=get_article_title(article_text),
                    body=article_text,
                    selected_item=selected_item,
                    article_type=generated_article_type,
                )
            elapsed = time.perf_counter() - start_time
            st.session_state["quality_result"] = quality_result
            st.session_state["quality_time"] = elapsed
            st.success(f"品質チェック完了！ 処理時間：{elapsed:.1f}秒")
        except Exception as e:
            st.error(f"品質チェックエラー：{e}")

if st.session_state.get("quality_time") is not None:
    st.metric("品質チェック時間", f"{st.session_state['quality_time']:.1f}秒")


# --------------------------------
# 自動品質チェック・修正ループ
# --------------------------------

if st.session_state.get("generated_article"):
    st.divider()
    st.subheader("🤖 自動品質チェック・修正")
    st.caption("グミの品質チェックとボボの修正を最大3回まで自動で繰り返します。")

    if st.button("🤖 自動チェック・修正を開始", use_container_width=True):
        current_article = st.session_state["generated_article"]
        selected_item = normalize_product_info(st.session_state.get("generated_selected_item"))
        generated_article_type = st.session_state.get("generated_article_type", "一般記事")
        article_title = get_article_title(current_article)
        revision_count = 0
        approved = False
        quality_result = ""
        start_time = time.perf_counter()

        try:
            with st.spinner("グミが品質をチェックしています..."):
                quality_result = check_article_quality(
                    title=article_title,
                    body=current_article,
                    selected_item=selected_item,
                    article_type=generated_article_type,
                )
                approved = is_quality_approved(quality_result)

                while not approved and revision_count < 3:
                    with st.spinner(f"ボボが記事を修正しています... ({revision_count + 1}/3)"):
                        revised_article = revise_article(
                            title=article_title,
                            body=current_article,
                            quality_result=quality_result,
                            selected_item=selected_item,
                            article_type=generated_article_type,
                        )
                        if not revised_article or not revised_article.strip():
                            st.warning("修正後の記事を取得できませんでした。")
                            break

                        if generated_article_type == "アフィリエイト記事":
                            revised_article = ensure_pr_disclosure(revised_article.strip())
                            revised_article = insert_affiliate_link(revised_article, selected_item)
                            if not has_affiliate_link_block(revised_article):
                                st.error("アフィリエイトリンクを確認できません。安全のため自動修正を停止しました。")
                                break

                        current_article = revised_article.strip()
                        revision_count += 1

                    with st.spinner("グミが修正後の記事を再チェックしています..."):
                        quality_result = check_article_quality(
                            title=article_title,
                            body=current_article,
                            selected_item=selected_item,
                            article_type=generated_article_type,
                        )
                        approved = is_quality_approved(quality_result)
                    if approved:
                        break

            article_changed = current_article != st.session_state["generated_article"]
            st.session_state["generated_article"] = current_article
            st.session_state["quality_result"] = quality_result
            st.session_state["auto_quality_revision_count"] = revision_count
            st.session_state["auto_quality_approved"] = approved
            st.session_state["quality_time"] = time.perf_counter() - start_time

            if article_changed:
                st.session_state["article_revision"] = st.session_state.get("article_revision", 0) + 1

            if approved:
                st.success(f"公開推奨になりました！ 修正回数：{revision_count}回")
            else:
                st.warning(f"自動修正を終了しました。修正回数：{revision_count}回。最終結果を人間が確認してください。")
            st.rerun()
        except Exception as e:
            st.error(f"自動品質チェック中にエラーが発生しました：{e}")

    if st.session_state.get("auto_quality_approved") is not None:
        if st.session_state["auto_quality_approved"]:
            st.success("最終判定：公開推奨")
        else:
            st.warning("最終判定：人間による確認が必要です")
        st.write("自動修正回数：", st.session_state.get("auto_quality_revision_count", 0), "回")


# --------------------------------
# グミのチェック結果・手動修正
# --------------------------------

if st.session_state.get("quality_result"):
    st.markdown("### 📝 グミのチェック結果")
    st.markdown(st.session_state["quality_result"])
    st.divider()
    st.subheader("🛠️ ボボによる自動修正")
    st.caption("グミの指摘を反映し、記事の種類に合わせて修正します。")

    if st.button("✍️ ボボに記事を自動修正させる", use_container_width=True):
        try:
            start_time = time.perf_counter()
            with st.spinner("ボボがグミの指摘を反映しています..."):
                current_article = st.session_state["generated_article"]
                quality_result = st.session_state["quality_result"]
                selected_item = normalize_product_info(st.session_state.get("generated_selected_item"))
                generated_article_type = st.session_state.get("generated_article_type", "一般記事")

                revised_article = revise_article(
                    title=get_article_title(current_article),
                    body=current_article,
                    quality_result=quality_result,
                    selected_item=selected_item,
                    article_type=generated_article_type,
                )
                elapsed = time.perf_counter() - start_time

                if not revised_article or not revised_article.strip():
                    st.error("修正後の記事が空でした。")
                else:
                    revised_article = revised_article.strip()
                    if generated_article_type == "アフィリエイト記事":
                        revised_article = ensure_pr_disclosure(revised_article)
                        revised_article = insert_affiliate_link(revised_article, selected_item)
                        if not has_affiliate_link_block(revised_article):
                            st.error("自動修正後の記事にアフィリエイトリンクを挿入できませんでした。")
                            st.stop()

                    st.session_state["original_generated_article"] = current_article
                    st.session_state["previous_quality_result"] = quality_result
                    st.session_state["generated_article"] = revised_article
                    st.session_state["article_revision"] += 1
                    st.session_state["revision_time"] = elapsed
                    st.session_state.pop("quality_result", None)
                    st.session_state.pop("quality_time", None)
                    st.success(f"ボボが記事を修正しました！ 処理時間：{elapsed:.1f}秒")
                    st.info("修正後の記事をグミに再チェックさせてください。")
        except Exception as e:
            st.error(f"記事の自動修正エラー：{e}")

if st.session_state.get("revision_time") is not None:
    st.metric("自動修正時間", f"{st.session_state['revision_time']:.1f}秒")

if st.session_state.get("original_generated_article"):
    with st.expander("📄 修正前の記事を確認する"):
        st.text_area(
            "修正前の記事",
            value=st.session_state["original_generated_article"],
            height=300,
            disabled=True,
            key="original_article_preview",
        )
    if st.session_state.get("previous_quality_result"):
        with st.expander("📋 修正前の品質チェック結果"):
            st.markdown(st.session_state["previous_quality_result"])


# --------------------------------
# 生成記事の確認・保存
# --------------------------------

if st.session_state.get("generated_article"):
    st.subheader("📄 生成された記事")
    generated_text = st.session_state["generated_article"]
    revision = st.session_state.get("article_revision", 0)
    generated_article_type = st.session_state.get("generated_article_type", "一般記事")

    st.caption(f"記事の種類：{generated_article_type}")
    st.caption(f"記事の修正回数：{revision}回")

    if generated_article_type == "アフィリエイト記事":
        if has_affiliate_link_block(generated_text):
            st.success("アフィリエイトリンク：記事末尾に挿入済み")
        else:
            st.error("アフィリエイトリンク：未挿入です")

    # 記事生成ごとに異なる表示キーを使用
    generation_version = st.session_state.get(
        "generated_article_version", 0
    )
    preview_key = f"generated_article_preview_{generation_version}_{revision}"

    st.text_area(
        "記事内容",
        value=generated_text,
        height=400,
        key=preview_key,
    )

    if st.button("📚 この記事を保存する", use_container_width=True):
        generated_text = st.session_state.get(preview_key, generated_text)
        generated_item = normalize_product_info(
            st.session_state.get("generated_selected_item")
        )
        generated_type = st.session_state.get(
            "generated_article_type", "一般記事"
        )
        if generated_type == "アフィリエイト記事":
            if not generated_item:
                st.error("商品情報がありません。記事を保存できません。")
            elif generated_item.get("is_demo"):
                st.error("⚠️ テスト用商品を使用した記事は保存できません。")
            elif not is_product_verified(generated_item):
                st.error("商品情報が未確認、またはURLが不足しているため、記事を保存できません。")
            else:
                generated_text = insert_affiliate_link(generated_text, generated_item)
                if not has_affiliate_link_block(generated_text):
                    st.error("アフィリエイトリンクが挿入されていないため、保存を中止しました。")
                    st.stop()

                title = get_article_title(generated_text)
                add_article(title, generated_text, product_info=generated_item)
                clear_generated_session()
                st.success("記事と商品情報を保存しました！")
                st.rerun()
        else:
            title = get_article_title(generated_text)
            add_article(title, generated_text, product_info=None)
            clear_generated_session()
            st.success("記事を保存しました！")
            st.rerun()

st.divider()


# --------------------------------
# 保存済み記事・編集・品質チェック
# --------------------------------

st.header("📚 保存済み記事")
saved_articles = get_articles()

if saved_articles:
    article_options = {
        f"{article['title']}（ID：{article['id']}）": article
        for article in saved_articles
    }
    selected_title = st.selectbox(
        "編集する記事を選択",
        list(article_options.keys()),
        key="saved_article_selector_saved_articles",
    )
    selected_article = article_options[selected_title]
    article_id = selected_article["id"]

    title_key = f"saved_title_{article_id}"
    body_key = f"saved_body_{article_id}"
    quality_key = f"saved_quality_{article_id}"
    quality_body_key = f"saved_quality_body_{article_id}"
    quality_title_key = f"saved_quality_title_{article_id}"
    pending_revision_key = f"pending_saved_revision_{article_id}"
    pending_affiliate_body_key = f"pending_saved_affiliate_body_{article_id}"
    auto_count_key = f"saved_auto_revision_count_{article_id}"
    auto_approved_key = f"saved_auto_approved_{article_id}"
    auto_result_key = f"saved_auto_result_{article_id}"

    if title_key not in st.session_state:
        st.session_state[title_key] = selected_article["title"]
    if body_key not in st.session_state:
        st.session_state[body_key] = selected_article["body"]
    if pending_revision_key in st.session_state:
        st.session_state[body_key] = st.session_state.pop(pending_revision_key)
    if pending_affiliate_body_key in st.session_state:
        st.session_state[body_key] = st.session_state.pop(pending_affiliate_body_key)

    st.subheader("✏️ 記事の編集")
    edited_title = st.text_input("記事タイトル", key=title_key)
    edited_body = st.text_area("記事本文", height=400, key=body_key)

    saved_article_type = detect_article_type(edited_body)
    st.caption(f"記事種類の判定：{saved_article_type}")

    saved_product_info = normalize_product_info(selected_article.get("product_info"))

    st.divider()
    st.subheader("🛒 保存済み記事の商品情報")

    if saved_article_type == "アフィリエイト記事":
        if saved_product_info:
            st.write(f"商品名：{saved_product_info.get('name', '未登録')}")
            st.write(f"取得元：{get_product_source(saved_product_info)}")
            st.write(f"確認状態：{saved_product_info.get('verification_status', '未確認')}")
            st.write(f"商品ページ：{saved_product_info.get('url') or '未登録'}")
            st.write(f"アフィリエイトURL：{'登録済み' if saved_product_info.get('affiliate_url') else '未登録'}")

            if is_product_verified(saved_product_info):
                st.success("保存済み商品情報：確認済み")
            else:
                st.warning("保存済み商品情報は未確認です。商品ページを確認してからチェックを完了してください。")

            if st.button("現在選択中の商品情報で差し替える", key=f"replace_saved_product_{article_id}", use_container_width=True):
                current_item = normalize_product_info(st.session_state.get("selected_rakuten_item"))
                if not current_item:
                    st.warning("先に上部の商品登録欄で正しい商品を選択してください。")
                elif not is_product_verified(current_item):
                    st.warning("選択中の商品が未確認です。商品情報を確認済みにしてから差し替えてください。")
                else:
                    update_article(
                        article_id,
                        edited_title.strip() or selected_article["title"],
                        edited_body,
                        product_info=current_item,
                        update_product_info=True,
                    )
                    clear_saved_quality_state(article_id)
                    st.success("商品情報を差し替えて保存しました。")
                    st.rerun()
        else:
            st.warning(
                "この保存済み記事には商品情報がありません。"
                "過去の記事は、正しい商品を選択して紐付ける必要があります。"
            )
            current_item = normalize_product_info(st.session_state.get("selected_rakuten_item"))
            if current_item:
                st.write(f"現在選択中の商品：{current_item.get('name', '商品名未登録')}")
                if is_product_verified(current_item):
                    if st.button("この商品情報をこの記事に紐付ける", key=f"attach_saved_product_{article_id}", use_container_width=True):
                        update_article(
                            article_id,
                            edited_title.strip() or selected_article["title"],
                            edited_body,
                            product_info=current_item,
                            update_product_info=True,
                        )
                        clear_saved_quality_state(article_id)
                        st.success("商品情報を保存済み記事に紐付けました。")
                        st.rerun()
                else:
                    st.warning("選択中の商品も未確認です。商品ページを確認し、確認済みにしてから紐付けてください。")
            else:
                st.info("上部のA8.net商品選択または手動商品登録で、この記事で実際に紹介している商品を選択してください。")
    else:
        st.info("一般記事のため、商品情報の紐付け・商品確認は不要です。")

    # --------------------------------
    # 保存済み記事ごとのA8.net広告リンク管理
    # --------------------------------

    if saved_article_type == "アフィリエイト記事" and saved_product_info:
        st.divider()
        st.subheader("🔗 この記事専用のA8.net広告リンク")
        st.caption("この記事だけで使用する広告リンクを登録します。ほかの記事のリンクは変更されません。")
        saved_affiliate_url = st.text_input(
            "A8.net広告URL",
            value=saved_product_info.get("affiliate_url", ""),
            key=f"saved_affiliate_url_{article_id}",
            placeholder="https://px.a8.net/ から始まるURL",
        )
        if st.button("この記事の広告リンクを保存・更新", key=f"save_saved_affiliate_url_{article_id}", use_container_width=True):
            try:
                updated_body, updated_product_info = replace_saved_affiliate_url(
                    edited_body,
                    saved_product_info,
                    saved_affiliate_url,
                )
                update_article(
                    article_id,
                    edited_title.strip() or selected_article["title"],
                    updated_body,
                    product_info=updated_product_info,
                    update_product_info=True,
                )
                # ウィジェット生成後に body_key を直接変更すると Streamlit が例外を出すため、
                # 次回 rerun のウィジェット生成前に反映する pending キーへ退避する。
                st.session_state[pending_affiliate_body_key] = updated_body
                clear_saved_quality_state(article_id)
                st.success("この記事専用の広告リンクを保存しました。他の記事のリンクは変更していません。")
                st.rerun()
            except Exception as e:
                st.error(f"広告リンクの保存エラー：{e}")

    # --------------------------------
    # 公開・アクセス・報酬管理
    # --------------------------------

    st.divider()
    st.subheader("📈 note公開・収益管理")
    st.caption("noteに投稿した後、公開URLと記事ごとの累計実績を登録します。")

    current_publication_status = selected_article.get("publication_status") or "未公開"
    if current_publication_status not in ["未公開", "公開済み"]:
        current_publication_status = "未公開"

    tracking_url_key = f"tracking_url_{article_id}"
    tracking_status_key = f"tracking_status_{article_id}"
    tracking_date_key = f"tracking_date_{article_id}"
    tracking_click_key = f"tracking_click_{article_id}"
    tracking_commission_key = f"tracking_commission_{article_id}"

    if tracking_url_key not in st.session_state:
        st.session_state[tracking_url_key] = selected_article.get("note_url") or ""
    if tracking_status_key not in st.session_state:
        st.session_state[tracking_status_key] = current_publication_status

    existing_date = selected_article.get("published_at")
    if isinstance(existing_date, str):
        try:
            existing_date = date.fromisoformat(existing_date[:10])
        except ValueError:
            existing_date = None
    if tracking_date_key not in st.session_state:
        st.session_state[tracking_date_key] = existing_date or date.today()

    if tracking_click_key not in st.session_state:
        st.session_state[tracking_click_key] = safe_int(selected_article.get("click_count"))
    if tracking_commission_key not in st.session_state:
        st.session_state[tracking_commission_key] = safe_int(selected_article.get("commission_yen"))

    st.radio(
        "公開状態",
        ["未公開", "公開済み"],
        horizontal=True,
        key=tracking_status_key,
    )
    st.text_input(
        "note記事URL",
        key=tracking_url_key,
        placeholder="https://note.com/...",
    )
    st.date_input(
        "公開日",
        key=tracking_date_key,
    )
    st.number_input(
        "クリック数",
        min_value=0,
        step=1,
        key=tracking_click_key,
        help="noteやASPで確認した記事ごとの累計クリック数を入力してください。",
    )
    st.number_input(
        "発生報酬額（円）",
        min_value=0,
        step=100,
        key=tracking_commission_key,
        help="ASPで確認した記事ごとの累計報酬額を入力してください。",
    )

    if selected_article.get("note_url"):
        st.link_button(
            "🔗 登録済みのnote記事を開く",
            selected_article["note_url"],
            use_container_width=True,
        )

    if st.button(
        "💾 公開・アクセス・報酬情報を保存",
        key=f"save_tracking_{article_id}",
        use_container_width=True,
    ):
        tracking_status = st.session_state[tracking_status_key]
        tracking_url = st.session_state[tracking_url_key].strip()
        tracking_date = st.session_state[tracking_date_key]
        tracking_clicks = st.session_state[tracking_click_key]
        tracking_commission = st.session_state[tracking_commission_key]

        if tracking_status == "公開済み" and not tracking_url:
            st.warning("公開済みにする場合はnote記事URLを入力してください。")
        elif tracking_url and not (
            tracking_url.startswith("https://note.com/")
            or tracking_url.startswith("http://note.com/")
        ):
            st.warning("note記事URLを確認してください。https://note.com/ から始まるURLを入力してください。")
        else:
            try:
                update_article_tracking(
                    article_id=article_id,
                    publication_status=tracking_status,
                    note_url=tracking_url,
                    published_at=tracking_date.isoformat() if tracking_status == "公開済み" else None,
                    click_count=tracking_clicks,
                    commission_yen=tracking_commission,
                )
                st.success("公開・アクセス・報酬情報を保存しました！")
                st.rerun()
            except Exception as e:
                st.error(f"公開管理情報の保存エラー：{e}")

    st.divider()

    # --------------------------------
    # 保存済み記事の品質チェック
    # --------------------------------

    st.subheader("🔍 保存済み記事の品質チェック")

    if st.button("🔍 この保存済み記事を品質チェック", key=f"saved_check_button_{article_id}", use_container_width=True):
        if not edited_title.strip():
            st.warning("記事タイトルを入力してください。")
        elif not edited_body.strip():
            st.warning("記事本文を入力してください。")
        elif saved_article_type == "アフィリエイト記事" and not saved_product_info:
            st.warning("商品情報が記事に紐付いていません。正しい商品を選択して紐付けてください。")
        else:
            try:
                with st.spinner("グミが記事を確認しています..."):
                    quality_result = check_article_quality(
                        title=edited_title.strip(),
                        body=edited_body,
                        selected_item=saved_product_info if saved_article_type == "アフィリエイト記事" else None,
                        article_type=saved_article_type,
                    )
                st.session_state[quality_key] = quality_result
                st.session_state[quality_body_key] = edited_body
                st.session_state[quality_title_key] = edited_title.strip()
                st.session_state.pop(auto_count_key, None)
                st.session_state.pop(auto_approved_key, None)
                st.session_state.pop(auto_result_key, None)
                st.success("品質チェックが完了しました！")
                st.rerun()
            except Exception as e:
                st.error(f"品質チェックエラー：{e}")

    current_quality_result = st.session_state.get(quality_key)
    quality_is_current = (
        current_quality_result
        and st.session_state.get(quality_body_key) == edited_body
        and st.session_state.get(quality_title_key) == edited_title.strip()
    )

    if quality_is_current:
        st.markdown("### 📋 グミのチェック結果")
        st.markdown(current_quality_result)

        st.divider()
        st.subheader("🤖 保存済み記事の自動チェック・修正")
        st.caption("グミの品質チェックとボボの修正を最大3回まで繰り返します。")

        if st.button("🤖 自動チェック・修正を開始", key=f"saved_auto_revision_button_{article_id}", use_container_width=True):
            current_article = edited_body
            article_title = edited_title.strip()
            quality_result = current_quality_result
            revision_count = 0
            approved = False

            saved_product_info = normalize_product_info(selected_article.get("product_info"))

            try:
                with st.spinner("グミが品質を確認しています..."):
                    approved = is_quality_approved(quality_result)

                    while not approved and revision_count < 3:
                        with st.spinner(f"ボボが記事を修正しています... ({revision_count + 1}/3)"):
                            revised_article = revise_article(
                                title=article_title,
                                body=current_article,
                                quality_result=quality_result,
                                selected_item=saved_product_info if saved_article_type == "アフィリエイト記事" else None,
                                article_type=saved_article_type,
                            )
                            if not revised_article or not revised_article.strip():
                                st.warning("修正後の記事を取得できなかったため停止しました。")
                                break

                            revised_article = revised_article.strip()

                            if saved_article_type == "アフィリエイト記事":
                                revised_article = ensure_pr_disclosure(revised_article)
                                affiliate_block = extract_affiliate_block(edited_body)
                                if affiliate_block:
                                    revised_article = revised_article.split(AFFILIATE_BLOCK_START, 1)[0].rstrip()
                                    revised_article += "\n\n" + affiliate_block

                            current_article = revised_article
                            revision_count += 1

                        with st.spinner("グミが修正後の記事を再チェックしています..."):
                            quality_result = check_article_quality(
                                title=article_title,
                                body=current_article,
                                selected_item=saved_product_info if saved_article_type == "アフィリエイト記事" else None,
                                article_type=saved_article_type,
                            )
                            approved = is_quality_approved(quality_result)

                        if approved:
                            break

                st.session_state[pending_revision_key] = current_article
                st.session_state[quality_key] = quality_result
                st.session_state[quality_body_key] = current_article
                st.session_state[quality_title_key] = article_title
                st.session_state[auto_count_key] = revision_count
                st.session_state[auto_approved_key] = approved
                st.session_state[auto_result_key] = quality_result
                st.success(f"自動チェック・修正が終了しました。修正回数：{revision_count}回")
                st.rerun()
            except Exception as e:
                st.error(f"保存済み記事の自動修正エラー：{e}")

    elif current_quality_result:
        st.warning("記事が変更されています。最新の編集内容を再チェックしてください。")

    if auto_count_key in st.session_state:
        st.divider()
        st.subheader("📊 自動修正の実行結果")
        st.metric("自動修正回数", f"{st.session_state[auto_count_key]}回")
        if st.session_state.get(auto_approved_key):
            st.success("最終判定：公開推奨")
        else:
            st.warning("最終判定：人間による確認が必要です。指摘内容を確認してください。")
        if st.session_state.get(auto_result_key):
            with st.expander("📋 自動修正後のグミの判定結果"):
                st.markdown(st.session_state[auto_result_key])


    # --------------------------------
    # 保存済み記事の更新
    # --------------------------------

    st.divider()
    st.subheader("💾 記事の保存")

    if st.button("💾 記事を更新・保存", key=f"saved_update_button_{article_id}", use_container_width=True):
        if not edited_title.strip() or not edited_body.strip():
            st.warning("タイトルと本文を入力してください。")
        else:
            try:
                update_article(article_id, edited_title.strip(), edited_body.strip())
                clear_saved_quality_state(article_id)
                st.success("記事を更新・保存しました！")
                st.rerun()
            except Exception as e:
                st.error(f"記事の保存エラー：{e}")

    # --------------------------------
    # 保存済み記事の削除
    # --------------------------------


    st.divider()
    st.subheader("🗑️ 保存済み記事の削除")

    st.warning(
        "削除した記事は元に戻せません。"
        "記事に紐づく月別クリック数・報酬実績も一緒に削除されます。"
    )

    confirm_delete_key = "confirm_delete_article_id"

    if st.button(
        "🗑️ この記事を削除する",
        key=f"delete_article_button_{article_id}",
        use_container_width=True,
    ):
        st.session_state[confirm_delete_key] = str(article_id)
        st.rerun()

    if st.session_state.get(confirm_delete_key) == str(article_id):
        st.error(
            f"本当に「{selected_article.get('title', '無題の記事')}」を削除しますか？"
        )

        st.caption(
            "この記事の本文・商品情報・公開管理情報・"
            "関連する月別実績が削除されます。"
        )

        delete_col1, delete_col2 = st.columns(2)

        with delete_col1:
            if st.button(
                "削除を確定する",
                key=f"confirm_delete_{article_id}",
                type="primary",
                use_container_width=True,
            ):
                try:
                    delete_article(article_id)
                    clear_article_session(article_id)
                    st.session_state.pop(confirm_delete_key, None)

                    st.success("記事と関連する月別実績を削除しました。")
                    st.rerun()

                except Exception as e:
                    st.error(f"記事の削除に失敗しました：{e}")

        with delete_col2:
            if st.button(
                "キャンセル",
                key=f"cancel_delete_{article_id}",
                use_container_width=True,
            ):
                st.session_state.pop(confirm_delete_key, None)
                st.rerun()


    # --------------------------------
    # 保存済み記事一覧
    # --------------------------------

    st.divider()
    st.subheader("📖 保存済み記事一覧")
    for article in saved_articles:
        with st.expander(article["title"]):
            st.caption(f"状態：{article.get('status', '下書き')}")
            publication_status = article.get("publication_status") or "未公開"
            st.caption(f"公開状態：{publication_status}")
            st.caption(f"クリック数：{safe_int(article.get('click_count')):,}")
            st.caption(f"報酬額：¥{safe_int(article.get('commission_yen')):,}")
            if article.get("note_url"):
                st.markdown(f"[note記事を開く]({article['note_url']})")
            st.markdown(article["body"])
else:
    st.info("まだ保存された記事はありません。")


# --------------------------------
# 今後の開発予定
# --------------------------------

st.divider()
st.header("🚀 今後の開発予定")
st.markdown("""
- 楽天アフィリエイトAPIとの連携強化
- 商品リサーチの自動化
- 商品紹介記事の品質チェック
- アクセス数・収益分析の強化
- note投稿作業の効率化
- A8.net提携商品のカタログ拡張
""")
st.caption(
    "現在は記事生成・保存・編集、タスク管理、商品リサーチ計画、楽天商品検索、"
    "手動商品登録、A8.net商品登録、商品情報確認、記事品質チェック、"
    "AIによる記事自動修正、アフィリエイトリンク自動挿入、"
    "note公開管理、記事ごとの累計クリック数・報酬額管理、"
    "月別クリック数・報酬額管理、A8.net月別CSV取り込み機能を搭載しています。"
)


# --------------------------------
# 商品リサーチ計画
# --------------------------------

st.divider()
st.header("🔎 商品リサーチ")
st.write("クルミが商品リサーチの調査計画を作成します。")

with st.form("product_research_form"):
    research_keyword = st.text_input("検索キーワード", placeholder="例：ワイヤレスイヤホン")
    research_category = st.selectbox(
        "商品ジャンル",
        ["家電", "日用品", "食品・飲料", "美容・健康", "ファッション", "趣味・アウトドア", "その他"],
    )
    research_budget = st.number_input("想定予算（円）", min_value=0, value=5000, step=500)
    research_target = st.text_area("リサーチの条件", placeholder="例：口コミが多く、コストパフォーマンスが良い商品")
    research_submit = st.form_submit_button("🔍 クルミに調査させる", use_container_width=True)

if research_submit:
    if not research_keyword.strip():
        st.warning("検索キーワードを入力してください。")
    else:
        try:
            with st.spinner("クルミが調査計画を作成しています..."):
                research_result = create_research_plan(
                    research_keyword.strip(),
                    research_category,
                    research_budget,
                    research_target.strip(),
                )
            st.session_state["research_result"] = research_result
            st.success("クルミの調査計画が完成しました！")
        except Exception as e:
            st.error(f"リサーチエラー：{e}")

if st.session_state.get("research_result"):
    st.subheader("📋 クルミのリサーチ結果")
    st.markdown(st.session_state["research_result"])
    if st.button("🗑️ リサーチ結果を閉じる"):
        st.session_state.pop("research_result", None)
        st.rerun()


# --------------------------------
# 楽天市場 商品検索
# --------------------------------

st.divider()
st.header("🛒 楽天市場 商品検索")
st.caption("楽天API接続後は実際の商品を検索できます。現在はデモ検索でも動作確認できます。")

search_mode = st.radio(
    "検索方法",
    ["デモ商品でテスト", "楽天APIで検索"],
    horizontal=True,
    key="rakuten_search_mode",
)
if search_mode == "デモ商品でテスト":
    st.info("現在はテスト用の仮データを使用します。実際の価格・評価・販売情報ではありません。")
else:
    st.warning("楽天APIの認証情報が必要です。楽天ウェブサービスの登録画面が復旧するまで、実際の商品検索は利用できない可能性があります。")

with st.form("rakuten_search_form"):
    rakuten_keyword = st.text_input("商品検索キーワード", placeholder="例：ワイヤレスイヤホン")
    rakuten_hits = st.selectbox("取得する商品数", [5, 10, 20, 30], index=1)
    rakuten_sort = st.selectbox(
        "検索結果の並び順",
        ["-reviewCount", "-reviewAverage", "+itemPrice", "-itemPrice"],
        format_func=lambda value: {
            "-reviewCount": "口コミ件数が多い順",
            "-reviewAverage": "評価が高い順",
            "+itemPrice": "価格が安い順",
            "-itemPrice": "価格が高い順",
        }[value],
    )
    rakuten_submit = st.form_submit_button("🛒 商品を検索", use_container_width=True)

if rakuten_submit:
    if not rakuten_keyword.strip():
        st.warning("検索キーワードを入力してください。")
    else:
        try:
            if search_mode == "デモ商品でテスト":
                with st.spinner("テスト用商品データを準備しています..."):
                    rakuten_results = [{
                        "name": f"【テスト用】{rakuten_keyword.strip()}",
                        "price": "未確認",
                        "url": "",
                        "affiliate_url": "",
                        "image": "",
                        "review_average": "未確認",
                        "review_count": "未確認",
                        "shop_name": "テスト用ショップ",
                        "item_code": "DEMO-001",
                        "availability": "未確認",
                        "catchcopy": "アプリ動作確認用の商品データです。",
                        "caption": "実際の商品情報ではありません。",
                        "is_demo": True,
                        "source_type": "デモ商品",
                        "verification_status": "未確認",
                        "verified_by_user": False,
                    }]
                st.session_state["rakuten_results"] = rakuten_results
                st.session_state["rakuten_search_keyword"] = rakuten_keyword.strip()
                st.success("テスト用商品データを1件準備しました。")
            else:
                with st.spinner("楽天市場の商品を検索しています..."):
                    rakuten_results = search_rakuten_items(
                        keyword=rakuten_keyword.strip(),
                        hits=rakuten_hits,
                        sort=rakuten_sort,
                    )
                for item in rakuten_results:
                    item["is_demo"] = False
                    item["source_type"] = "楽天API取得"
                    item["verification_status"] = "未確認"
                    item["verified_by_user"] = False
                st.session_state["rakuten_results"] = rakuten_results
                st.session_state["rakuten_search_keyword"] = rakuten_keyword.strip()
                if rakuten_results:
                    st.success(f"{len(rakuten_results)}件の商品が見つかりました。")
                else:
                    st.info("該当する商品は見つかりませんでした。")
        except Exception as e:
            st.error(f"商品検索エラー：{e}")


# --------------------------------
# 楽天市場 商品検索結果
# --------------------------------

if "rakuten_results" in st.session_state:
    st.subheader("📦 商品検索結果")
    st.caption(f"検索キーワード：{st.session_state.get('rakuten_search_keyword', '')}")

    for index, item in enumerate(st.session_state["rakuten_results"]):
        with st.container(border=True):
            col_image, col_info = st.columns([1, 3])
            with col_image:
                if item.get("image"):
                    st.image(item["image"], use_container_width=True)
                else:
                    st.write("画像なし")
            with col_info:
                if item.get("is_demo"):
                    st.warning("テスト用の仮データ")
                st.markdown(f"**{item.get('name', '商品名未取得')}**")
                price = item.get("price", "未確認")
                if isinstance(price, (int, float)) and price > 0:
                    st.write(f"価格：{price:,.0f}円")
                else:
                    st.write(f"価格：{price}")
                st.write(f"ショップ：{item.get('shop_name', '未取得')}")
                st.write(f"評価：{item.get('review_average', '未確認')} / 5")
                st.write(f"口コミ件数：{item.get('review_count', '未確認')}件")

                product_url = item.get("affiliate_url") or item.get("url")
                if product_url:
                    st.link_button("商品ページを開く", product_url, use_container_width=True)
                    st.caption("アフィリエイトURL" if item.get("affiliate_url") else "通常の商品URLです。アフィリエイトURLは未取得です。")
                elif item.get("is_demo"):
                    st.caption("テストデータのため商品URLはありません。")
                else:
                    st.caption("商品URL・アフィリエイトURLは未取得です。")

                if st.button("✍️ この記事で紹介する", key=f"select_rakuten_item_{index}", use_container_width=True):
                    st.session_state["selected_rakuten_item"] = item
                    st.session_state["apply_selected_item_to_topic"] = True
                    st.success("商品を記事作成に設定しました！")
                    st.rerun()
