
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


# --------------------------------
# note公開・収益管理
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
