import os
import re
import streamlit as st
from google import genai


# ==========================================
# Gemini接続
# ==========================================

def get_gemini_client():
    api_key = st.secrets.get("GEMINI_API_KEY", "")

    if not api_key:
        api_key = os.environ.get("GEMINI_API_KEY", "")

    if not api_key:
        raise ValueError("GEMINI_API_KEY が設定されていません。")

    return genai.Client(api_key=api_key)


MODEL_CANDIDATES = [
    "gemini-3.5-flash-lite",
    "gemini-3.8-flash",
    "gemini-3.7-flash",
    "gemini-3.6-flash",
]


def generate_with_fallback(prompt, max_output_tokens=6000):
    client = get_gemini_client()
    last_error = None

    for model_name in MODEL_CANDIDATES:
        try:
            response = client.models.generate_content(
                model=model_name,
                contents=prompt,
                config={
                    "temperature": 0.2,
                    "max_output_tokens": max_output_tokens,
                },
            )

            if response and response.text:
                return response.text.strip()

        except Exception as e:
            last_error = e

    raise RuntimeError(
        f"Gemini生成に失敗しました。最終エラー：{last_error}"
    )


# ==========================================
# 商品情報
# ==========================================

def get_product_info(item):
    if not item:
        return {}

    return {
        "name": item.get("name", "未登録"),
        "price": item.get("price", "未確認"),
        "url": item.get("url", ""),
        "affiliate_url": item.get("affiliate_url", ""),
        "shop_name": item.get("shop_name", "未確認"),
        "review_average": item.get("review_average", "未確認"),
        "review_count": item.get("review_count", "未確認"),
        "source_type": item.get("source_type", "未確認"),
        "verification_status": item.get(
            "verification_status", "未確認"
        ),
        "verified_by_user": item.get(
            "verified_by_user", False
        ),
        "is_demo": item.get("is_demo", False),
    }


def format_product_info(item):
    info = get_product_info(item)

    if not info:
        return "商品情報なし"

    return f"""
商品名：{info["name"]}
価格：{info["price"]}
商品ページ：{info["url"]}
アフィリエイトURL：{info["affiliate_url"]}
ショップ名：{info["shop_name"]}
評価：{info["review_average"]}
口コミ件数：{info["review_count"]}
情報取得元：{info["source_type"]}
確認状態：{info["verification_status"]}
ユーザー確認：{info["verified_by_user"]}
デモ商品：{info["is_demo"]}
"""


def is_product_verified(item):
    if not item:
        return False

    if item.get("is_demo", False):
        return False

    if item.get("verification_status") != "確認済み":
        return False

    if not item.get("verified_by_user", False):
        return False

    if not (item.get("url") or "").strip():
        return False

    if not (item.get("affiliate_url") or "").strip():
        return False

    return True


# ==========================================
# 根拠が必要な表現
# アフィリエイト記事専用
# ==========================================

UNVERIFIED_CLAIM_PATTERNS = [
    (r"話題の|話題になっている|注目の|注目されている|注目を集め", "話題・注目の根拠が必要"),
    (r"人気の|人気商品|人気ブランド|大人気|高い人気", "人気を示す根拠が必要"),
    (r"口コミで高評価|高評価が多い|評判が良い|好評", "口コミ・評判の根拠が必要"),
    (r"売れている|売れ筋|ランキング上位|ベストセラー", "販売実績・ランキングの根拠が必要"),
    (r"ダメージを軽減|ダメージを抑え|傷みにくい|髪を傷めない|負担を最小限", "ダメージ軽減効果の根拠が必要"),
    (r"ツヤが出る|ツヤ髪|艶髪|髪にツヤを与え", "仕上がり効果の根拠が必要"),
    (r"水分を保つ|水分を閉じ込め|潤いを保つ|保湿効果", "保湿・水分効果の根拠が必要"),
    (r"速い立ち上がり|すぐに使える|急速に温まる|高速加熱|立ち上がりが早|素早く.{0,15}(?:温ま|使用可能|使える)", "加熱時間の根拠が必要"),
    (r"短時間で|時短になる|時短につなが|素早くスタイリング|効率よく|時間を大幅に短縮|時間を短縮", "時間短縮効果の根拠が必要"),
    (r"高性能|優れた性能|抜群の性能|圧倒的", "性能を裏付ける根拠が必要"),
    (r"軽量|軽い設計|コンパクト|持ち運びやすい", "重量・寸法の根拠が必要"),
    (r"初心者でも簡単|誰でも使いやすい|使いやすい設計|手になじみやすい", "使いやすさの根拠が必要"),
    (r"手が疲れにくい|疲れにくい設計|負担を感じにくい|持ちやすさにこだわ", "使用感・負担軽減の根拠が必要"),
    (r"重バランス|重量バランス|バランスにこだわ", "本体設計・重量バランスの根拠が必要"),
    (r"摩擦を軽減|摩擦を抑え|摩擦を減ら|滑らかに滑る|スムーズなすべり|すべり心地|髪滑りの良い|髪の滑りが良い|髪滑りが良い|滑りの良いプレート|滑りやすいプレート", "プレート性能・摩擦軽減の根拠が必要"),
    (r"キューティクルへの負担を軽減|髪への負担を軽減|髪への負担を抑|熱による負担を軽減|熱ダメージを抑|プレートが髪に優しい|髪にやさしいプレート", "髪への負担軽減・プレート性能の根拠が必要"),
    (r"一度でしっかり|しっかりとクセを伸ばせ|確実に伸ばせ|クセをしっかり伸ば", "スタイリング効果の根拠が必要"),
    (r"オーバードライを防|乾燥を防|髪の水分を守|髪への負担を抑", "髪の乾燥・ダメージ抑制効果の根拠が必要"),
    (r"快適に使える|快適な使い心地|ストレスなく使える|使い心地が良い", "使用感・快適性の根拠が必要"),
    (r"おすすめです|おすすめできる|最適です|最適な商品", "推薦理由の具体性が必要"),
]


# ==========================================
# 未確認情報の透明な説明
# ==========================================

TRANSPARENT_PRICE_PATTERNS = [
    r"価格.{0,30}(?:未確認|未掲載|確認できません|確認してください|公式サイト|販売ページ)",
    r"値段.{0,30}(?:未確認|未掲載|確認できません|確認してください|公式サイト|販売ページ)",
    r"価格は.{0,40}(?:確認|公式サイト|販売ページ)",
    r"最新の価格.{0,40}(?:確認|公式サイト|販売ページ)",
    r"価格や仕様.{0,40}(?:確認|公式サイト|販売ページ)",
    r"販売価格.{0,40}(?:確認|公式サイト|販売ページ)",
    r"価格について.{0,40}(?:確認|公式サイト|販売ページ)",
    r"価格帯について.{0,40}(?:確認|公式サイト|販売ページ)",
    r"価格については.{0,40}(?:確認|公式サイト|販売ページ)",
    r"価格は.{0,40}(?:異なる|変わる|変動)",
]


def is_transparent_price_notice(article):
    if not article:
        return False

    return any(
        re.search(pattern, article)
        for pattern in TRANSPARENT_PRICE_PATTERNS
    )


# ==========================================
# 根拠確認表現の検出
# ==========================================

def detect_unverified_claims(
    article,
    item=None,
    article_type="一般記事"
):
    warnings = []

    if not article:
        return warnings

    is_affiliate = article_type == "アフィリエイト記事"

    if is_affiliate:
        for pattern, message in UNVERIFIED_CLAIM_PATTERNS:
            if re.search(pattern, article):
                warnings.append(message)

    guarantee_patterns = [
        (r"誰でも必ず", "対象者を限定しない成果保証表現"),
        (r"絶対に.{0,20}(失敗|成功|損し|効果)", "絶対的な保証表現"),
        (r"必ず.{0,30}(貯金|貯まる|稼げる|増える|減る|成功|効果|お金を残|家計を改善|節約でき)", "根拠のない成果保証表現"),
        (r"確実に.{0,30}(貯金|貯まる|稼げる|増える|減る|成功|効果|お金を残|家計を改善|節約でき|支出を減|貯蓄|資産を増)", "確実性を断定する成果保証表現"),
        (r"確実な.{0,20}(家計の改善|節約効果|貯蓄成果|成果につなが)", "確実性を断定する成果保証表現"),
        (r"毎月\d[\d,]*万円.{0,20}(貯金|貯まる)", "具体的な貯蓄成果の根拠が未確認"),
        (r"\d[\d,]*万円.{0,20}(必ず|絶対|確実に).{0,20}(貯金|貯まる|稼げる)", "金額を伴う成果保証表現"),
    ]

    for pattern, message in guarantee_patterns:
        if re.search(pattern, article):
            warnings.append(message)

    if is_affiliate:
        info = get_product_info(item)

        if info:
            price = str(info.get("price", "未確認"))
            review_count = str(info.get("review_count", "未確認"))
            review_average = str(info.get("review_average", "未確認"))

            price_unknown = price in ("", "未確認", "未登録", "None", "0")

            if price_unknown and not is_transparent_price_notice(article):
                if re.search(r"\d[\d,]*円|税込\d[\d,]*円", article):
                    warnings.append("価格情報が未確認なのに具体的価格を記載")

            reviews_unknown = review_count in ("", "未確認", "未登録", "None", "0")

            if reviews_unknown and re.search(
                r"口コミが多い|レビューが多い|口コミで|レビューで|評判が良い|高評価",
                article
            ):
                warnings.append("口コミ・評判の根拠が未確認")

            rating_unknown = review_average in ("", "未確認", "未登録", "None", "0")

            if rating_unknown and re.search(
                r"評価が高い|高評価|星[0-9]|評価[0-9.]+",
                article
            ):
                warnings.append("商品評価が未確認")

    return list(dict.fromkeys(warnings))


# ==========================================
# PR表記
# ==========================================

def has_pr_disclosure(article):
    if not article:
        return False

    return bool(re.search(
        r"PR|広告|アフィリエイト広告|プロモーション|広告を含み",
        article,
        re.IGNORECASE
    ))


def has_intro_disclosure(article):
    if not article:
        return False

    return bool(re.search(
        r"PR|広告|アフィリエイト広告|プロモーション",
        article[:500],
        re.IGNORECASE
    ))


# ==========================================
# 評価基準
# ==========================================

def get_evaluation_rules(article_type):
    if article_type == "アフィリエイト記事":
        return """
【アフィリエイト記事の厳格ルール】

・未確認の商品情報を事実として書かない
・価格、口コミ件数、評価は確認できた場合のみ記載
・人気、話題、売れ筋は根拠がない限り使用禁止
・性能、効果を断定しない
・商品情報と本文を照合する
・体験談を捏造しない
・公式情報で確認できない仕様を書かない
・メリット、デメリットを公平に説明
・PR表記を冒頭500文字以内に配置
・アフィリエイトリンク付近にも広告表記
・読者に誤解を与える表現を禁止
・根拠のないランキングや推薦を禁止
・使用感や疲れにくさを根拠なく断定しない
・時短や効果を根拠なく断定しない
・確認できない機能や仕様を創作しない
・プレートの滑り、摩擦、髪への負担軽減、キューティクル保護なども、公式情報や確認済み資料がない限り断定しない
・商品名や一般的なカテゴリ情報だけから、温度、素材、加工、性能、効果を推測しない

重大な問題が残っている場合「公開推奨」にしない。
価格未確認を透明に説明し、価格を断定していない場合、
それだけを重大な問題にしない。
軽微な表現上の問題だけで自動的に公開非推奨にしない。
"""
    return """
【一般記事のルール】

・商品情報の登録や確認は必要ない
・広告リンクを含まない一般記事ではPR表記は不要
・誤情報、根拠のない断定、誇張表現を避ける
・読者の悩みを解決する内容にする
・実体験を捏造しない
・情報の正確性、実用性、読みやすさを重視する
・商品未登録を理由に減点しない
・商品向けの性能、人気、口コミチェックを適用しない
・成果保証や絶対的な断定表現は確認する
・「おすすめ」という単語だけで重大な問題にしない
"""


# ==========================================
# 点数処理
# ==========================================

def extract_score(text):
    if not text:
        return None

    patterns = [
        r"【評価】\s*(\d{1,3})\s*点",
        r"評価[：:\s]*?(\d{1,3})\s*/\s*100",
        r"(\d{1,3})\s*/\s*100点",
        r"(\d{1,3})\s*点",
    ]

    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            return max(0, min(100, int(match.group(1))))

    return None


def replace_score(text, score):
    pattern = r"【評価】\s*\d{1,3}\s*点"

    if re.search(pattern, text):
        return re.sub(
            pattern,
            f"【評価】 {score}点",
            text,
            count=1
        )

    return f"【評価】 {score}点\n\n{text}"


def replace_judgment(text, judgment):
    pattern = r"【総合判定】[^\n]*"

    if re.search(pattern, text):
        return re.sub(
            pattern,
            f"【総合判定】 {judgment}",
            text,
            count=1
        )

    return f"【総合判定】 {judgment}\n\n{text}"


# ==========================================
# 品質チェック
# ==========================================

def check_article_quality(
    title,
    body,
    selected_item=None,
    article_type="一般記事"
):
    is_affiliate = article_type == "アフィリエイト記事"

    if is_affiliate:
        product_info = format_product_info(selected_item)
        product_verified = is_product_verified(selected_item)
        disclosure_exists = has_pr_disclosure(body)
        intro_disclosure_exists = has_intro_disclosure(body)
    else:
        product_info = "一般記事のため商品情報チェック対象外"
        product_verified = "対象外"
        disclosure_exists = "対象外"
        intro_disclosure_exists = "対象外"

    detected_claims = detect_unverified_claims(
        body,
        selected_item if is_affiliate else None,
        article_type=article_type
    )

    hard_issues = []

    if is_affiliate:
        if not selected_item:
            hard_issues.append(
                "保存済み記事に商品情報が引き継がれていません。商品情報を再確認してください。"
            )
        elif not product_verified:
            hard_issues.append(
                "商品情報が未確認、またはURL不足です。"
            )

        if not disclosure_exists:
            hard_issues.append(
                "PR・広告表記が記事内にありません。"
            )

        if not intro_disclosure_exists:
            hard_issues.append(
                "記事冒頭500文字以内にPR・広告表記がありません。"
            )

    prompt = f"""
あなたはAI Affiliate Officeの品質担当「グミ」です。

記事を厳格かつ公平にチェックしてください。

【記事タイトル】
{title}

【記事種類】
{article_type}

【商品情報】
{product_info}

【商品情報確認済み】
{product_verified}

【プログラム検出問題】
{detected_claims}

【重大な問題】
{hard_issues}

【PR表記】
記事内：{disclosure_exists}
冒頭：{intro_disclosure_exists}

【記事本文】
{body}

{get_evaluation_rules(article_type)}

【重要な採点方針】

・100点満点で評価する
・重大な問題は大幅減点
・軽微な表現問題は適切な範囲で減点
・警告が1つあるだけで59点以下にしない
・透明性のある説明は評価する
・記事の構成、読みやすさ、情報の正確性を評価する
・根拠のない性能や人気を断定している場合は減点する
・問題の重大度と点数を比例させる
・プログラム検出問題を無視しない
・検出された表現が本文に実在するか確認する
・確認できない性能や使用感を事実として扱わない
・「髪滑り」「プレートの摩擦」「髪への負担軽減」「キューティクルへの負担」も性能・効果の主張として確認する
・商品情報欄に記載がない仕様を、商品名や一般論から推測して補わない
・根拠が確認できない場合は、該当表現を問題として具体的に示す

【一般記事についての特別ルール】

一般記事の場合、商品登録、商品確認、商品URL、
アフィリエイトURL、PR表記を評価対象にしない。
商品情報がないことを重大な問題にしない。
一般的な情報記事として評価する。

【出力形式】

【総合判定】 公開推奨 / 修正後に公開推奨 / 公開非推奨
【評価】 100点満点

【重大な問題】
なければ「なし」

【根拠確認が必要な表現】
文章と理由

【修正箇所】
修正前と修正案

【良い点】
記事の良い部分

【最終アドバイス】
公開前の必要作業
"""

    ai_result = generate_with_fallback(
        prompt,
        max_output_tokens=5000
    )

    if not ai_result:
        ai_result = "品質チェック結果を取得できませんでした。"

    ai_score = extract_score(ai_result)

    if ai_score is None:
        ai_score = 50

    score_limit = 100
    forced_judgment = None

    guarantee_detected = any(
        "保証表現" in claim
        or "成果保証" in claim
        or "貯蓄成果" in claim
        for claim in detected_claims
    )

    if is_affiliate:
        if not product_verified:
            score_limit = min(score_limit, 49)
            forced_judgment = "公開非推奨"

        if hard_issues:
            score_limit = min(score_limit, 49)
            forced_judgment = "公開非推奨"

        if detected_claims:
            score_limit = min(score_limit, 79)

    elif guarantee_detected:
        score_limit = min(score_limit, 79)

    final_score = min(ai_score, score_limit)

    if final_score < 60:
        final_judgment = "公開非推奨"
    elif final_score < 80:
        final_judgment = "修正後に公開推奨"
    else:
        final_judgment = "公開推奨"

    if forced_judgment == "公開非推奨":
        final_judgment = "公開非推奨"

    if is_affiliate and detected_claims and final_score >= 80:
        final_score = 79
        final_judgment = "修正後に公開推奨"

    ai_result = replace_score(ai_result, final_score)
    ai_result = replace_judgment(ai_result, final_judgment)

    notes = []

    if is_affiliate:
        if score_limit < 100:
            notes.append(
                f"プログラムによる点数上限：{score_limit}点"
            )

        if hard_issues:
            notes.extend(hard_issues)

        if detected_claims:
            notes.append(
                "根拠確認が必要な表現："
                + "、".join(detected_claims)
            )

    else:
        if detected_claims:
            notes.append(
                "確認を推奨する表現："
                + "、".join(detected_claims)
            )

        if guarantee_detected:
            notes.append(
                "成果保証表現を検出したため、点数上限を79点に設定"
            )

    if notes:
        ai_result += "\n\n【プログラムによる判定】\n"
        ai_result += "\n".join(
            f"・{note}"
            for note in notes
        )

    return ai_result


# ==========================================
# アフィリエイトリンク保護
# ==========================================

AFFILIATE_BLOCK_START = "<!-- AFFILIATE_BLOCK_START -->"
AFFILIATE_BLOCK_END = "<!-- AFFILIATE_BLOCK_END -->"


def extract_affiliate_block(article):
    if not article:
        return ""

    if (
        AFFILIATE_BLOCK_START in article
        and AFFILIATE_BLOCK_END in article
    ):
        start = article.find(AFFILIATE_BLOCK_START)
        end = article.find(AFFILIATE_BLOCK_END)

        if end >= start:
            return article[
                start:end + len(AFFILIATE_BLOCK_END)
            ]

    return ""


# ==========================================
# ボボ自動修正
# ==========================================

def revise_article(
    title,
    body,
    quality_result,
    selected_item=None,
    article_type="一般記事"
):
    original_affiliate_block = extract_affiliate_block(body)

    is_affiliate = article_type == "アフィリエイト記事"

    if is_affiliate:
        product_info = format_product_info(selected_item)
    else:
        product_info = "一般記事のため商品情報は対象外"

    detected_claims = detect_unverified_claims(
        body,
        selected_item if is_affiliate else None,
        article_type=article_type
    )

    prompt = f"""
あなたはAI Affiliate Officeの執筆担当「ボボ」です。

グミの品質チェック結果に従って記事を修正してください。

【タイトル】
{title}

【記事種類】
{article_type}

【商品情報】
{product_info}

【品質チェック結果】
{quality_result}

【プログラムが検出した表現】
{detected_claims}

【現在の記事】
{body}

【修正ルール】

・指摘事項をすべて修正する
・未確認情報を削除する
・価格、口コミ、評価を創作しない
・人気、話題、売れ筋を根拠なく書かない
・性能や効果を断定しない
・体験談を捏造しない
・公式情報で確認できない仕様を書かない
・読者に誤解を与える表現を削除する
・読みやすい日本語にする
・元の記事の良い構成は維持する
・一般記事では不要なPR表記を追加しない
・アフィリエイト記事は冒頭にPR表記を置く
・アフィリエイト記事はリンク付近にもPR表記を置く
・不要な挨拶を入れない
・記事本文のみを出力する

【根拠のない性能表現の扱い】

・「髪滑りが良い」「滑りの良いプレート」「摩擦を抑える」などは、根拠資料が商品情報に明記されていなければ削除する
・「キューティクルへの負担を軽減」「髪への負担を軽減」「熱による負担を抑える」などの効果表現も、根拠がなければ削除する
・削除した箇所を、別の性能表現や効果表現に置き換えない
・商品情報にない素材、加工、温度、加熱時間、重量、機能、使用感を推測して書き足さない
・根拠がない場合は、性能を説明する代わりに、購入前に公式販売ページで確認したい項目（温度設定、プレート仕様、サイズ、価格など）を中立的に案内する
・「一般的に」「設計によっては」などの言葉を付けても、当該商品にその性能があるように読める説明はしない
・確認済みの商品名やURLは変更しない

【一般記事の場合】

商品を紹介する広告記事に変更しない。
一般的な情報提供記事として修正する。
商品登録がないことを理由に内容を削除しない。
読者の疑問や悩みを解決する記事を維持する。

【アフィリエイト記事の場合】

商品情報が未確認の場合は、
確認できる事実と確認が必要な情報を明確に区別する。
元のアフィリエイトリンク、商品名、URLを
勝手に変更しない。

【出力上の注意】

・記事本文だけを出力する
・修正内容の解説や採点結果は出力しない
・元の記事にない事実を追加しない
"""

    revised_article = generate_with_fallback(
        prompt,
        max_output_tokens=6000
    )

    if not revised_article:
        return body

    revised_article = revised_article.strip()

    if original_affiliate_block:
        if AFFILIATE_BLOCK_START in revised_article:
            revised_article = revised_article.split(
                AFFILIATE_BLOCK_START,
                1
            )[0].rstrip()

        revised_article = (
            revised_article.rstrip()
            + "\n\n"
            + original_affiliate_block
        )

    if is_affiliate:
        if not has_intro_disclosure(revised_article):
            revised_article = (
                "※本記事にはアフィリエイト広告が含まれています。\n\n"
                + revised_article.lstrip()
            )

    return revised_article
