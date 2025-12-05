import argparse
import csv
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Optional, Dict, Tuple

import requests
from requests.adapters import HTTPAdapter
from urllib.parse import urlparse, urlunparse, urljoin

try:
    from bs4 import BeautifulSoup
except ImportError:
    raise SystemExit(
        "Модуль BeautifulSoup (bs4) не знайдено.\n"
        "Встанови його командою:\n\n"
        "    pip install beautifulsoup4\n"
    )

# ----------------------------------------
# Глобальна HTTP-сесія з пулом з'єднань
# ----------------------------------------
SESSION = requests.Session()
adapter = HTTPAdapter(pool_connections=50, pool_maxsize=50)
SESSION.mount("http://", adapter)
SESSION.mount("https://", adapter)

print_lock = threading.Lock()
progress_counter = 0
total_tasks = 0


def print_safe(msg: str) -> None:
    """Потокобезпечний друк у консоль."""
    with print_lock:
        print(msg)


def normalize_url(url: str) -> str:
    """
    Нормалізує URL для коректного порівняння:
    - обрізає пробіли
    - робить scheme та host у нижньому регістрі
    - прибирає зайві слеші в кінці шляху
    - прибирає фрагмент (#...)
    """
    if not url:
        return ""
    url = url.strip()
    try:
        parsed = urlparse(url)
        scheme = parsed.scheme.lower()
        netloc = parsed.netloc.lower()

        # якщо хочеш ігнорувати www., розкоментуй:
        # if netloc.startswith("www."):
        #     netloc = netloc[4:]

        path = parsed.path or "/"
        if path != "/":
            path = path.rstrip("/")
            if not path:
                path = "/"
        query = parsed.query
        return urlunparse((scheme, netloc, path, "", query, ""))
    except Exception:
        return url


def extract_canonical(html: str, base_url: str) -> Optional[str]:
    """Дістає canonical з HTML (як абсолютний URL, якщо він був відносний)."""
    soup = BeautifulSoup(html, "html.parser")
    for link in soup.find_all("link", rel=True, href=True):
        rel_val = link.get("rel")
        if isinstance(rel_val, list):
            rels = [r.lower() for r in rel_val]
        else:
            rels = [r.lower() for r in str(rel_val).split()]
        if "canonical" in rels:
            href = link.get("href").strip()
            canonical = urljoin(base_url, href)
            return canonical
    return None


def fetch_and_check(page_url: str, expected_canonical: str) -> Dict[str, str]:
    """
    Відправляє запит на page_url, дістає canonical зі сторінки
    та порівнює його з expected_canonical (з 2-ї колонки файлу).
    """
    result = {
        "page_url": page_url,
        "final_url": "",
        "expected_canonical": expected_canonical,
        "canonical_on_page": "",
        "status_code": "",
        "issue": "",
        "error": "",
    }

    try:
        resp = SESSION.get(
            page_url,
            timeout=20,
            allow_redirects=True,
            headers={"User-Agent": "CanonicalChecker/1.1"},
        )
        result["status_code"] = str(resp.status_code)
        result["final_url"] = resp.url

        if resp.status_code >= 400:
            result["issue"] = "http_error"
            return result

        content_type = resp.headers.get("Content-Type", "").lower()
        if "text/html" not in content_type:
            result["issue"] = "non_html"
            return result

        canonical = extract_canonical(resp.text, resp.url)
        if not canonical:
            result["issue"] = "no_canonical"
            return result

        result["canonical_on_page"] = canonical

        # порівнюємо canonical зі сторінки з очікуваним з файлу
        norm_expected = normalize_url(expected_canonical)
        norm_canon = normalize_url(canonical)

        if norm_expected != norm_canon:
            result["issue"] = "canonical_mismatch"
        else:
            result["issue"] = "ok"

    except requests.RequestException as e:
        result["issue"] = "request_error"
        result["error"] = str(e)
    except Exception as e:
        result["issue"] = "unknown_error"
        result["error"] = str(e)

    return result


def iter_input_rows(input_path: str) -> Tuple[str, str]:
    """
    Зчитує файл urls.csv:
    - 1-а колонка: URL сторінки
    - 2-а колонка: очікуваний canonical
    """
    with open(input_path, "r", encoding="utf-8", newline="") as f:
        reader = csv.reader(f)
        for row in reader:
            if len(row) < 2:
                continue
            page = row[0].strip()
            expected = row[1].strip()
            if page and expected:
                yield page, expected


def main():
    global total_tasks, progress_counter

    parser = argparse.ArgumentParser(
        description=(
            "Перевірка canonical-тегів: порівнює canonical на сторінці "
            "з очікуваним canonical із 2-ї колонки файлу CSV."
        )
    )
    parser.add_argument(
        "--input",
        "-i",
        required=True,
        help="Шлях до CSV-файлу з URL. 1-а колонка: сторінка, 2-а: очікуваний canonical.",
    )
    parser.add_argument(
        "--output",
        "-o",
        required=True,
        help="Шлях до вихідного CSV-файлу зі сторінками, де canonical не збігається або є помилки.",
    )
    parser.add_argument(
        "--threads",
        "-t",
        type=int,
        default=10,
        help="Кількість потоків (за замовчуванням 10).",
    )

    args = parser.parse_args()

    rows = list(iter_input_rows(args.input))
    total_tasks = len(rows)

    if total_tasks == 0:
        print("У вхідному файлі немає валідних рядків (2+ колонки).")
        return

    print(f"Знайдено {total_tasks} рядків. Починаю перевірку...")

    results = []

    with ThreadPoolExecutor(max_workers=args.threads) as executor:
        future_to_row = {
            executor.submit(fetch_and_check, page, expected): (page, expected)
            for page, expected in rows
        }

        for future in as_completed(future_to_row):
            res = future.result()
            progress_counter += 1

            if progress_counter % 10 == 0 or progress_counter == total_tasks:
                print_safe(f"Оброблено {progress_counter}/{total_tasks}")

            results.append(res)

    # Записуємо у звіт тільки проблемні рядки (де issue != ok)
    with open(args.output, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=[
                "page_url",
                "final_url",
                "expected_canonical",
                "canonical_on_page",
                "status_code",
                "issue",
                "error",
            ],
        )
        writer.writeheader()
        for r in results:
            if r.get("issue") != "ok":
                writer.writerow(r)

    print("Готово!")
    print(
        "У вихідному файлі збережені лише ті сторінки, де canonical відсутній, "
        "не збігається з очікуваним із CSV або сталася помилка."
    )


if __name__ == "__main__":
    main()