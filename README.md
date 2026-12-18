# 大學選課系統（University Course Registration System）

以 Agent 為核心的大學選課系統：學生與教師可以透過**網頁介面**或**英文自然語言聊天機器人**操作，兩者共用同一份 PostgreSQL 資料庫。

## 系統架構

```
┌──────────────┐        /api         ┌─────────────────────────────────────────┐
│  React 前端   │ ──────────────────▶ │  Django 後端                             │
│  (Vite)      │   Vite proxy 轉發    │                                         │
│  - 學生頁面   │                     │  api/       REST API、登入 session、RBAC │
│  - 教師頁面   │                     │  agent/     LangGraph Agent ──▶ Ollama   │
│  - 聊天面板   │                     │               │       (Llama 3.2 3B)    │
└──────────────┘                     │               ▼ 只能呼叫既定工具          │
                                     │  services/  共用商業邏輯                  │
                                     │   - enrollment  加退選、18 學分、防衝堂    │
                                     │   - grading     成績指派                  │
                                     │   - permissions 角色權限                  │
                                     │   - gmail       確認信（Gmail API）       │
                                     └───────────────┬─────────────────────────┘
                                                     ▼
                                              ┌──────────────┐
                                              │  PostgreSQL  │
                                              └──────────────┘
```

- **網頁與 Agent 共用 `services/`**：學分上限、衝堂檢核、角色權限只實作一次，兩條路徑都會生效。
- **Agent 不直接寫 SQL**：LangGraph 只能呼叫 `agent/tools.py` 裡定義好的工具，工具再呼叫 `services/`。
- **併發控制**：加選在資料庫交易中使用 `SELECT ... FOR UPDATE` 列鎖，加上 `UNIQUE (student_id, course_id, academic_year)` 約束，避免多人同時加選造成超收或超修。
- **寄信時機**：選課結果先成功寫入資料庫，才寄確認信；寄信失敗不會回滾選課。

### 目錄結構

```
backend/
  config/                      Django 設定（settings 從 .env 讀取）
  registration/
    models.py                  users / courses / course_schedules / enrollments
    migrations/                資料表結構與約束
    services/                  共用商業邏輯（網頁與 Agent 共用）
    api/                       REST API、middleware、權限 decorator
    agent/                     LangGraph 圖（graph.py）與工具（tools.py）
    management/commands/       管理指令（Gmail 授權、展示資料、壓力測試）
  requirements.txt
  .env.example                 環境變數範本
frontend/
  src/components/              Login、StudentView、TeacherView、AgentChatPanel
  vite.config.js               /api 轉發到 Django（預設 http://127.0.0.1:8000）
```

## 環境需求

- Python 3.12 以上
- Node.js 20 以上
- PostgreSQL 17
- [Ollama](https://ollama.com/)（使用聊天機器人時才需要）

## 資料庫

### 資料表

| 資料表 | 說明 | 主要欄位 |
|---|---|---|
| `users` | 學生與教師 | `user_id`（PK）、`name`、`department`、`grade`、`max_credits`（預設 18）、`role`（`student` / `teacher`）、`email` |
| `courses` | 課程 | `id`（PK）、`course_code`、`course_name`、`course_type`（`Required` / `Elective`）、`credits`、`instructor_id`（FK → users）、`enrollment_cap`、`course_level`、`offering_department`、`semester`（`1` / `2`）、`open_to_non_majors` |
| `course_schedules` | 上課時段 | `course_id`（FK → courses）、`day_period`、`classroom`；PK 為 (`course_id`, `day_period`) |
| `enrollments` | 選課紀錄與成績 | `id`（PK）、`student_id`（FK → users）、`course_id`（FK → courses）、`academic_year`（如 `115-1`）、`enrollment_status`（`enrolled` / `dropped` / `completed`）、`score`（0–100） |

```
users ──< courses ──< course_schedules
  │          │
  └──< enrollments >──┘
```

- `courses` 以 (`course_code`, `semester`) 為唯一值
- `enrollments` 以 (`student_id`, `course_id`, `academic_year`) 為唯一值，資料庫層級防止同學期重複加選

### 建立步驟

1. 建立空的 PostgreSQL 資料庫：

   ```bash
   createdb -U postgres databaseProject
   ```

2. 設定環境變數（在 `backend/`）：

   ```bash
   cp .env.example .env
   ```

   至少填入 `DJANGO_SECRET_KEY`（任意長亂數字串）以及 `DB_NAME`、`DB_USER`、`DB_PASSWORD`。其他變數的說明寫在 `.env.example` 的註解裡。

3. 安裝套件並建立資料表：

   ```bash
   python -m venv ../.venv
   ../.venv/Scripts/activate        # macOS / Linux：source ../.venv/bin/activate
   pip install -r requirements.txt
   python manage.py migrate
   ```

### 資料

本 repo 不附資料，請自行在 `users`、`courses`、`course_schedules` 新增使用者與課程資料。

## 啟動

**後端**（在 `backend/`）：

```bash
python manage.py runserver
```

**前端**（在 `frontend/`）：

```bash
npm install
npm run dev
```

打開 http://localhost:5173 登入：
- **帳號**：你的 email（限 `@gmail.com`、`@yahoo.com.tw`、`@mail.ntust.edu.tw`），選課確認信會寄到這個信箱
- **密碼**：`users` 表中的 `user_id`（學號或教師編號）

**聊天機器人**需要先下載模型並啟動 Ollama：

```bash
ollama pull llama3.2:3b
```

## 寄送確認信（選用）

預設 `MAIL_BACKEND=console`，確認信只會寫在後端 log。要實際寄信：

1. 在 Google Cloud Console 建立 OAuth「桌面應用程式」憑證，下載 JSON，存成 `backend/secrets/gcp-oauth.keys.json`
2. 執行 `python manage.py gmail_authorize`，用瀏覽器登入寄件用的 Gmail 帳號
3. 把 `.env` 的 `MAIL_BACKEND` 改成 `gmail`

`backend/secrets/` 內的憑證和 token 已列入 `.gitignore`，不要提交。

## 測試

```bash
cd backend
python manage.py test registration
```

測試會在 Django 自動建立的獨立測試資料庫上執行，不影響本機資料。
