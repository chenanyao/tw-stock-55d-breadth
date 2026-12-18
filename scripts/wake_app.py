from playwright.sync_api import sync_playwright

URL = "https://tw-stock-55d.streamlit.app/"

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page()
    print(f"正在開啟 {URL} ...")
    page.goto(URL, timeout=60000)
    page.wait_for_timeout(5000)  # 等待 5 秒讓頁面載入

    # 檢查是否出現休眠喚醒按鈕
    wake_btn = page.locator("button:has-text('Yes, get this app back up!')")
    if wake_btn.count() > 0:
        print("偵測到休眠畫面，自動點擊喚醒按鈕...")
        wake_btn.first.click()
        page.wait_for_timeout(15000)  # 等待 15 秒讓 App 啟動
        print("已成功觸發喚醒！")
    else:
        print("網站目前為清醒狀態，已重置 12 小時休眠計時器！")

    browser.close()
