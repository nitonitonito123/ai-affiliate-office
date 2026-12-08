
from datetime import date, datetime, timezone

import streamlit as st
from supabase import create_client


# --------------------------------
# Supabase接続
# --------------------------------

@st.cache_resource
def get_client():
    url = st.secrets["SUPABASE_URL"]
    key = st.secrets["SUPABASE_SECRET_KEY"]
    return create_client(url, key)


# --------------------------------
# データベース初期化・接続確認
# --------------------------------

def init_db():
    client = get_client()

    client.table("tasks").select("id").limit(1).execute()
    client.table("articles").select("id").limit(1).execute()
    client.table("article_monthly_stats").select("id").limit(1).execute()
    client.table("a8_daily_stats").select("id").limit(1).execute()
    client.table("a8_monthly_stats").select("id").limit(1).execute()


# --------------------------------
# タスク管理
# --------------------------------

def get_tasks():
    client = get_client()

    result = (
        client.table("tasks")
        .select("*")
        .order("id", desc=True)
        .execute()
    )

    return result.data or []


def add_task(title, staff="", details="", priority="中"):
    client = get_client()

    result = client.table("tasks").insert({
        "title": title,
        "staff": staff,
        "details": details,
        "priority": priority,
        "status": "未着手"
    }).select("*").execute()

    if not result.data:
        raise RuntimeError("タスクの保存結果を確認できませんでした。")

    return result.data[0]


def update_task_status(task_id, status):
    client = get_client()

    result = (
        client.table("tasks")
        .update({"status": status})
        .eq("id", task_id)
        .execute()
    )

    return result.data


def delete_task(task_id):
    client = get_client()
    client.table("tasks").delete().eq("id", task_id).execute()


# --------------------------------
# 記事管理
# --------------------------------

def get_articles():
    client = get_client()

    result = (
        client.table("articles")
        .select("*")
        .order("id", desc=True)
        .execute()
    )

    return result.data or []


def add_article(title, body, product_info=None):
    client = get_client()

    data = {
        "title": title,
        "body": body,
        "status": "下書き",
        "product_info": product_info
    }

    result = (
        client.table("articles")
        .insert(data)
        .select("*")
        .execute()
    )

    if not result.data:
        raise RuntimeError("記事の保存結果を確認できませんでした。")

    return result.data[0]


def update_article(
    article_id,
    title,
    body,
    product_info=None,
    update_product_info=False
):
    client = get_client()

    data = {
        "title": title,
        "body": body
    }

    if update_product_info:
        data["product_info"] = product_info

    result = (
        client.table("articles")
        .update(data)
        .eq("id", article_id)
        .execute()
    )

    return result.data


def delete_article(article_id):
    """
    記事と、その記事に紐づく月別実績を削除する。
    削除前の確認は app.py 側で行う。
    """

    client = get_client()

    # 先に記事別月次実績を削除
    (
        client.table("article_monthly_stats")
        .delete()
        .eq("article_id", article_id)
        .execute()
    )

    # 記事本体を削除
    result = (
        client.table("articles")
        .delete()
        .eq("id", article_id)
        .execute()
    )

    return result.data


# --------------------------------
# 記事の公開・実績管理
# --------------------------------

def update_article_tracking(
    article_id,
    note_url,
    publication_status,
    published_at,
    click_count,
    commission_yen
):
    client = get_client()

    data = {
        "note_url": note_url or None,
        "publication_status": publication_status,
        "published_at": published_at,
        "click_count": int(click_count or 0),
        "commission_yen": int(commission_yen or 0)
    }

    result = (
        client.table("articles")
        .update(data)
        .eq("id", article_id)
        .execute()
    )

    return result.data


# --------------------------------
# 記事別月次実績
# --------------------------------

def get_monthly_stats():
    client = get_client()

    result = (
        client.table("article_monthly_stats")
        .select("*")
        .order("report_month", desc=False)
        .execute()
    )

    return result.data or []


def upsert_monthly_stat(
    article_id,
    report_month,
    click_count,
    commission_yen
):
    client = get_client()

    if isinstance(report_month, datetime):
        month_date = report_month.date().replace(day=1)
    elif isinstance(report_month, date):
        month_date = report_month.replace(day=1)
    else:
        month_date = date.fromisoformat(
            str(report_month)[:10]
        ).replace(day=1)

    clicks = int(click_count or 0)
    commission = int(commission_yen or 0)

    if clicks < 0 or commission < 0:
        raise ValueError(
            "クリック数と報酬額は0以上で入力してください。"
        )

    data = {
        "article_id": int(article_id),
        "report_month": month_date.isoformat(),
        "click_count": clicks,
        "commission_yen": commission,
        "updated_at": datetime.now(timezone.utc).isoformat()
    }

    result = (
        client.table("article_monthly_stats")
        .upsert(
            data,
            on_conflict="article_id,report_month"
        )
        .select("*")
        .execute()
    )

    return result.data


# --------------------------------
# A8実績：数値変換
# --------------------------------

def _a8_int(value):
    if value is None:
        return 0

    text_value = str(value).strip()

    if text_value in ("", "-", "－", "None", "nan"):
        return 0

    text_value = (
        text_value
        .replace(",", "")
        .replace("円", "")
        .replace("件", "")
        .replace("%", "")
        .strip()
    )

    try:
        return int(float(text_value))
    except (ValueError, TypeError):
        return 0


def _a8_date(value):
    if isinstance(value, datetime):
        return value.date()

    if isinstance(value, date):
        return value

    return date.fromisoformat(str(value)[:10])


def _a8_month(value):
    if isinstance(value, datetime):
        return value.date().replace(day=1)

    if isinstance(value, date):
        return value.replace(day=1)

    value = str(value).strip()

    if len(value) == 7:
        return date.fromisoformat(value + "-01")

    return date.fromisoformat(value[:10]).replace(day=1)


# --------------------------------
# A8日別実績：保存・更新
# --------------------------------

def upsert_a8_daily_stats(rows):
    client = get_client()

    if not rows:
        return []

    now = datetime.now(timezone.utc).isoformat()
    records = []

    for row in rows:
        report_date = _a8_date(row.get("report_date"))

        site_name = str(row.get("site_name", "")).strip()
        program_name = str(row.get("program_name", "")).strip()

        if not site_name or not program_name:
            raise ValueError(
                "A8のサイト名とプログラム名が必要です。"
            )

        records.append({
            "site_name": site_name,
            "program_name": program_name,
            "report_date": report_date.isoformat(),
            "impression_count": _a8_int(
                row.get("impression_count")
            ),
            "click_count": _a8_int(
                row.get("click_count")
            ),
            "ctr": str(row.get("ctr") or ""),
            "occurrence_count": _a8_int(
                row.get("occurrence_count")
            ),
            "occurrence_amount": _a8_int(
                row.get("occurrence_amount")
            ),
            "cvr": str(row.get("cvr") or ""),
            "epc": str(row.get("epc") or ""),
            "confirmed_count": _a8_int(
                row.get("confirmed_count")
            ),
            "confirmed_amount": _a8_int(
                row.get("confirmed_amount")
            ),
            "confirmed_rate": str(
                row.get("confirmed_rate") or ""
            ),
            "cancelled_count": _a8_int(
                row.get("cancelled_count")
            ),
            "cancelled_amount": _a8_int(
                row.get("cancelled_amount")
            ),
            "unconfirmed_count": _a8_int(
                row.get("unconfirmed_count")
            ),
            "unconfirmed_amount": _a8_int(
                row.get("unconfirmed_amount")
            ),
            "updated_at": now
        })

    result = (
        client.table("a8_daily_stats")
        .upsert(
            records,
            on_conflict="site_name,program_name,report_date"
        )
        .select("*")
        .execute()
    )

    return result.data or []


# --------------------------------
# A8日別実績：取得
# --------------------------------

def get_a8_daily_stats(
    site_name=None,
    program_name=None,
    start_date=None,
    end_date=None
):
    client = get_client()

    query = (
        client.table("a8_daily_stats")
        .select("*")
        .order("report_date", desc=False)
    )

    if site_name:
        query = query.eq("site_name", site_name)

    if program_name:
        query = query.eq("program_name", program_name)

    if start_date:
        query = query.gte(
            "report_date",
            _a8_date(start_date).isoformat()
        )

    if end_date:
        query = query.lte(
            "report_date",
            _a8_date(end_date).isoformat()
        )

    result = query.execute()

    return result.data or []


# --------------------------------
# A8月別実績：保存・更新
# --------------------------------

def upsert_a8_monthly_stats(rows, source_filename=""):
    """
    A8期間別レポートの月別実績を保存する。
    同じ年月は上書きし、再取り込みによる二重計上を防ぐ。
    """

    client = get_client()

    if not rows:
        return []

    now = datetime.now(timezone.utc).isoformat()
    records = []

    for row in rows:
        report_month = _a8_month(row.get("report_month"))

        records.append({
            "report_month": report_month.isoformat(),
            "impression_count": _a8_int(
                row.get("impression_count")
            ),
            "click_count": _a8_int(
                row.get("click_count")
            ),
            "ctr": str(row.get("ctr") or ""),
            "occurrence_count": _a8_int(
                row.get("occurrence_count")
            ),
            "occurrence_amount": _a8_int(
                row.get("occurrence_amount")
            ),
            "cvr": str(row.get("cvr") or ""),
            "epc": str(row.get("epc") or ""),
            "confirmed_count": _a8_int(
                row.get("confirmed_count")
            ),
            "confirmed_amount": _a8_int(
                row.get("confirmed_amount")
            ),
            "confirmed_rate": str(
                row.get("confirmed_rate") or ""
            ),
            "cancelled_count": _a8_int(
                row.get("cancelled_count")
            ),
            "cancelled_amount": _a8_int(
                row.get("cancelled_amount")
            ),
            "unconfirmed_count": _a8_int(
                row.get("unconfirmed_count")
            ),
            "unconfirmed_amount": _a8_int(
                row.get("unconfirmed_amount")
            ),
            "source_filename": source_filename,
            "updated_at": now
        })

    result = (
        client.table("a8_monthly_stats")
        .upsert(
            records,
            on_conflict="report_month"
        )
        .select("*")
        .execute()
    )

    return result.data or []


# --------------------------------
# A8月別実績：取得
# --------------------------------

def get_a8_monthly_stats(
    start_month=None,
    end_month=None
):
    client = get_client()

    query = (
        client.table("a8_monthly_stats")
        .select("*")
        .order("report_month", desc=False)
    )

    if start_month:
        query = query.gte(
            "report_month",
            _a8_month(start_month).isoformat()
        )

    if end_month:
        query = query.lte(
            "report_month",
            _a8_month(end_month).isoformat()
        )

    result = query.execute()

    return result.data or []
