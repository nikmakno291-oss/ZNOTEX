const $ = (id) => document.getElementById(id);
let mode = "login";
let token = localStorage.getItem("znotex_token");

document.querySelectorAll(".tab").forEach((button) => {
  button.addEventListener("click", () => {
    mode = button.dataset.mode;
    document.querySelectorAll(".tab").forEach((item) => item.classList.toggle("active", item === button));
    $("form-title").textContent = mode === "login" ? "С возвращением" : "Создать аккаунт";
    $("form-subtitle").textContent = mode === "login" ? "Войди, чтобы открыть свои сообщения." : "Придумай имя пользователя и пароль.";
    $("submit-auth").innerHTML = mode === "login" ? 'Продолжить <span>→</span>' : 'Зарегистрироваться <span>→</span>';
    $("password").autocomplete = mode === "login" ? "current-password" : "new-password";
    $("auth-error").textContent = "";
  });
});

async function api(path, options = {}) {
  const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
  if (token) headers.Authorization = `Bearer ${token}`;
  const response = await fetch(path, { ...options, headers });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || "Не удалось выполнить запрос");
  return data;
}

$("auth-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("auth-error").textContent = "";
  $("submit-auth").disabled = true;
  try {
    const data = await api(`/api/${mode}`, {
      method: "POST",
      body: JSON.stringify({ username: $("username").value.trim(), password: $("password").value })
    });
    token = data.token;
    localStorage.setItem("znotex_token", token);
    showChat();
  } catch (error) {
    $("auth-error").textContent = error.message;
  } finally {
    $("submit-auth").disabled = false;
  }
});

function renderMessages(items) {
  const box = $("messages");
  box.replaceChildren();
  if (!items.length) {
    const empty = document.createElement("div");
    empty.className = "empty";
    empty.textContent = "Пока сообщений нет. Начни общение!";
    box.append(empty);
    return;
  }
  items.forEach((item) => {
    const card = document.createElement("article");
    card.className = "message";
    const author = document.createElement("strong");
    author.textContent = item.username;
    const body = document.createElement("p");
    body.textContent = item.text;
    const time = document.createElement("time");
    time.textContent = new Date(item.created_at + "Z").toLocaleString();
    card.append(author, body, time);
    box.append(card);
  });
  box.scrollTop = box.scrollHeight;
}

async function refreshMessages() {
  renderMessages(await api("/api/messages"));
}

async function showChat() {
  try {
    await api("/api/me");
    $("auth").classList.add("hidden");
    $("chat").classList.remove("hidden");
    await refreshMessages();
  } catch {
    token = null;
    localStorage.removeItem("znotex_token");
    $("auth").classList.remove("hidden");
    $("chat").classList.add("hidden");
  }
}

$("message-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const input = $("message-text");
  const text = input.value.trim();
  if (!text) return;
  try {
    await api("/api/messages", { method: "POST", body: JSON.stringify({ text }) });
    input.value = "";
    await refreshMessages();
  } catch (error) {
    alert(error.message);
  }
});

$("logout").addEventListener("click", () => {
  token = null;
  localStorage.removeItem("znotex_token");
  $("chat").classList.add("hidden");
  $("auth").classList.remove("hidden");
});

if (token) showChat();
