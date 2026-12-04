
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


# --------------------------------
# タスク取得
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


# --------------------------------
# 記事取得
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


# --------------------------------
# タスク追加
# --------------------------------

def add_task(title, staff="", details="", priority="中"):
    client = get_client()

    result = (
        client.table("tasks")
        .insert({
            "title": title,
            "staff": staff,
            "details": details,
            "priority": priority,
            "status": "未着手"
        })
        .select("*")
        .execute()
    )

    if not result.data:
        raise RuntimeError(
            "タスクの保存結果を確認できませんでした。"
        )

    return result.data[0]


# --------------------------------
# タスク進捗更新
# --------------------------------

def update_task_status(task_id, status):
    client = get_client()

    result = (
        client.table("tasks")
        .update({"status": status})
        .eq("id", task_id)
        .execute()
    )

    return result.data


# --------------------------------
# タスク削除
# --------------------------------

def delete_task(task_id):
    client = get_client()

    client.table("tasks").delete().eq(
        "id", task_id
    ).execute()


# --------------------------------
# 記事追加
# 商品情報も一緒に保存する
# --------------------------------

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
        raise RuntimeError(
            "記事の保存結果を確認できませんでした。"
        )

    return result.data[0]


# --------------------------------
# 記事更新
# 商品情報は指定された場合だけ更新
# --------------------------------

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


# --------------------------------
# 記事の公開・アクセス・報酬情報更新
# --------------------------------

def update_article_tracking(
    article_id,
    publication_status="未公開",
    note_url="",
    published_at=None,
    click_count=0,
    commission_yen=0
):
    client = get_client()

    try:
        click_count = max(0, int(click_count or 0))
        commission_yen = max(0, int(commission_yen or 0))
    except (TypeError, ValueError):
        raise ValueError(
            "クリック数と報酬額は0以上の整数で入力してください。"
        )

    if publication_status not in ["未公開", "公開済み"]:
        raise ValueError("公開状態の指定が正しくありません。")

    data = {
        "publication_status": publication_status,
        "note_url": (note_url or "").strip() or None,
        "published_at": published_at or None,
        "click_count": click_count,
        "commission_yen": commission_yen
    }

    result = (
        client.table("articles")
        .update(data)
        .eq("id", article_id)
        .select("*")
        .execute()
    )

    if not result.data:
        raise RuntimeError(
            "公開管理情報の保存結果を確認できませんでした。"
        )

    return result.data[0]
