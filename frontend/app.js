const $ = (id) => document.getElementById(id);
let mode = "login";
let token = localStorage.getItem("znotex_token");
let economyView = "shop";
let catalog = [];
let activeChatId = null;
let currentUserId = null;
let chatRefreshTimer = null;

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
  if (!response.ok) {
    const detail = data.detail;
    let message = "Не удалось выполнить запрос";
    if (typeof detail === "string") {
      message = detail;
    } else if (Array.isArray(detail)) {
      message = detail.map((item) => {
        const field = Array.isArray(item.loc) ? item.loc.filter((part) => part !== "body").join(".") : "";
        const reason = item.msg || "Проверь введённые данные";
        if (reason.includes("String should match pattern")) return "Имя пользователя: только латинские буквы, цифры и _.";
        if (reason.includes("at least") || reason.includes("min_length")) return field === "password" ? "Пароль должен содержать минимум 8 символов." : "Имя пользователя должно содержать минимум 3 символа.";
        if (reason.includes("at most") || reason.includes("max_length")) return "Слишком длинное значение.";
        return field ? field + ": " + reason : reason;
      }).join(" ");
    } else if (detail && typeof detail === "object") {
      message = detail.message || detail.msg || message;
    }
    throw new Error(message);
  }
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
    empty.textContent = "Здесь пока пусто. Напиши первое сообщение!";
    box.append(empty); return;
  }
  items.forEach((item) => {
    const card = document.createElement("article");
    card.className = "message" + (item.sender_id === currentUserId ? " own" : "");
    const author = document.createElement("strong");
    author.textContent = item.sender_id === currentUserId ? "Ты" : item.username;
    const body = document.createElement("p"); body.textContent = item.text;
    const time = document.createElement("time"); time.textContent = new Date(item.created_at + "Z").toLocaleString();
    card.append(author, body, time); box.append(card);
  });
  box.scrollTop = box.scrollHeight;
}

async function refreshChats() {
  const chats = await api("/api/chats");
  const box = $("chat-list"); box.replaceChildren();
  if (!chats.length) { const empty = document.createElement('p'); empty.className = 'sidebar-empty'; empty.textContent = 'Диалогов пока нет'; box.append(empty); }
  chats.forEach((chat) => {
    const button = document.createElement('button');
    button.className = 'chat-list-item' + (chat.id === activeChatId ? ' selected' : '');
    const avatar = document.createElement('span'); avatar.className = 'chat-avatar'; avatar.textContent = chat.username.slice(0,1).toUpperCase();
    const info = document.createElement('span'); info.className = 'chat-list-info';
    const name = document.createElement('strong'); name.textContent = chat.username;
    const last = document.createElement('small'); last.textContent = chat.last_message || 'Начните общение';
    info.append(name,last); button.append(avatar,info);
    button.addEventListener('click', () => openChat(chat.id, chat.username)); box.append(button);
  });
}

async function openChat(chatId, username) {
  activeChatId = chatId;
  $("dialog-placeholder").classList.add("hidden"); $("dialog-active").classList.remove("hidden");
  $("dialog-username").textContent = "@" + username;
  await refreshDirectMessages(); await refreshChats();
}

async function refreshDirectMessages() {
  if (!activeChatId) return;
  const items = await api("/api/chats/" + activeChatId + "/messages"); renderMessages(items);
}

async function searchUsers(query) {
  const box = $("user-results"); box.replaceChildren();
  if (query.trim().length < 2) return;
  const users = await api("/api/users/search?q=" + encodeURIComponent(query.trim()));
  users.forEach((user) => {
    const button = document.createElement('button'); button.className = 'search-result'; button.textContent = '＋  @' + user.username;
    button.addEventListener('click', async () => {
      try {
        const chat = await api("/api/chats", { method: "POST", body: JSON.stringify({ username: user.username }) });
        $("user-search").value = ""; box.replaceChildren(); await refreshChats(); await openChat(chat.id, chat.username);
      } catch (error) { setStatus(error.message, true); }
    }); box.append(button);
  });
  if (!users.length) { const empty = document.createElement('p'); empty.className = 'sidebar-empty'; empty.textContent = 'Никого не найдено'; box.append(empty); }
}
async function refreshWallet() {
  const wallet = await api("/api/economy/wallet");
  $("balance").textContent = wallet.balance.toLocaleString("ru-RU");
}

function setStatus(message, isError = false) {
  $("economy-status").textContent = message;
  $("economy-status").classList.toggle("error", isError);
}

async function loadCatalog() {
  catalog = await api("/api/gifts/catalog");
}

function renderShop() {
  const box = $("economy-content");
  box.replaceChildren();
  const grid = document.createElement("div");
  grid.className = "gift-grid";
  catalog.forEach((gift) => {
    const card = document.createElement("article");
    card.className = "gift-card";
    const icon = document.createElement("div");
    icon.className = "gift-icon";
    icon.classList.add("gift-art", `gift-art-${gift.code || "default"}`);
    icon.setAttribute("aria-hidden", "true");
    const title = document.createElement("strong");
    title.textContent = gift.title;
    const rarity = document.createElement("small");
    rarity.textContent = gift.rarity;
    const price = document.createElement("span");
    price.className = "gift-price";
    price.textContent = `✦ ${gift.price} FOM`;
    const button = document.createElement("button");
    button.className = "gift-action";
    button.textContent = "Купить";
    button.addEventListener("click", async () => {
      try {
        await api(`/api/gifts/buy/${gift.id}`, { method: "POST" });
        await refreshWallet();
        setStatus(`Подарок «${gift.title}» добавлен в коллекцию!`);
      } catch (error) { setStatus(error.message, true); }
    });
    card.append(icon, title, rarity, price, button);
    grid.append(card);
  });
  box.append(grid);
}

async function renderCollection() {
  const box = $("economy-content");
  box.replaceChildren();
  const gifts = await api("/api/gifts/inventory");
  if (!gifts.length) {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = "Коллекция пока пустая. Загляни в магазин!";
    box.append(empty);
    return;
  }
  gifts.forEach((gift) => {
    const row = document.createElement("article");
    row.className = "inventory-item";
    const info = document.createElement("div");
    const name = document.createElement("strong");
    name.textContent = gift.title;
    const mark = document.createElement("span");
    mark.className = `gift-mini-icon gift-art-${gift.code || "default"}`;
    mark.setAttribute("aria-hidden", "true");
    name.prepend(mark);
    const detail = document.createElement("small");
    detail.textContent = `${gift.rarity} · обмен: ${gift.redeem_value} FOM`;
    info.append(name, detail);
    const actions = document.createElement("div");
    actions.className = "inventory-actions";
    const send = document.createElement("button");
    send.className = "quiet";
    send.textContent = "Подарить";
    send.addEventListener("click", async () => {
      const username = prompt("Имя пользователя, которому отправить подарок:");
      if (!username) return;
      try {
        const result = await api("/api/gifts/send", { method: "POST", body: JSON.stringify({ gift_instance_id: gift.instance_id, username: username.trim() }) });
        setStatus(result.message);
        await renderCollection();
      } catch (error) { setStatus(error.message, true); }
    });
    const redeem = document.createElement("button");
    redeem.className = "gift-action secondary";
    redeem.textContent = `Обменять · ${gift.redeem_value}`;
    redeem.addEventListener("click", async () => {
      try {
        const result = await api("/api/gifts/redeem", { method: "POST", body: JSON.stringify({ gift_instance_id: gift.instance_id }) });
        await refreshWallet();
        setStatus(`Обмен выполнен: +${result.received} FOM`);
        await renderCollection();
      } catch (error) { setStatus(error.message, true); }
    });
    actions.append(send, redeem);
    row.append(info, actions);
    box.append(row);
  });
}

function renderTransfer() {
  const box = $("economy-content");
  box.replaceChildren();
  const form = document.createElement("form");
  form.className = "transfer-form";
  const username = document.createElement("input");
  username.placeholder = "Имя пользователя";
  username.minLength = 3;
  username.maxLength = 24;
  username.required = true;
  const amount = document.createElement("input");
  amount.type = "number";
  amount.min = "1";
  amount.max = "10000";
  amount.placeholder = "Сумма FOM";
  amount.required = true;
  const button = document.createElement("button");
  button.className = "gift-action";
  button.textContent = "Перевести FOM";
  form.append(username, amount, button);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      await api("/api/economy/transfer", { method: "POST", body: JSON.stringify({ username: username.value.trim(), amount: Number(amount.value) }) });
      await refreshWallet();
      form.reset();
      setStatus("Перевод успешно выполнен.");
    } catch (error) { setStatus(error.message, true); }
  });
  box.append(form);
}

async function switchEconomyView(view) {
  economyView = view;
  document.querySelectorAll(".economy-tab").forEach((item) => item.classList.toggle("active", item.dataset.view === view));
  setStatus("");
  if (view === "shop") renderShop();
  if (view === "collection") await renderCollection();
  if (view === "transfer") renderTransfer();
}

document.querySelectorAll(".economy-tab").forEach((button) => {
  button.addEventListener("click", () => switchEconomyView(button.dataset.view));
});

$("daily").addEventListener("click", async () => {
  try {
    const result = await api("/api/economy/daily", { method: "POST" });
    await refreshWallet();
    setStatus(`Получено +${result.received} FOM! Возвращайся завтра.`);
  } catch (error) { setStatus(error.message, true); }
});

async function showChat() {
  try {
    await api("/api/me");
    $("auth").classList.add("hidden");
    $("chat").classList.remove("hidden");
    currentUserId = (await api("/api/me")).id;
    await Promise.all([refreshChats(), refreshWallet(), loadCatalog()]);
    await switchEconomyView(economyView);
    if (chatRefreshTimer) clearInterval(chatRefreshTimer);
    chatRefreshTimer = setInterval(async () => { try { await refreshChats(); await refreshDirectMessages(); } catch {} }, 4000);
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
    if (!activeChatId) return;
    await api("/api/chats/" + activeChatId + "/messages", { method: "POST", body: JSON.stringify({ text }) });
    input.value = "";
    await refreshDirectMessages(); await refreshChats();
  } catch (error) { alert(error.message); }
});

$("logout").addEventListener("click", () => {
  token = null;
  activeChatId = null;
  if (chatRefreshTimer) clearInterval(chatRefreshTimer);
  localStorage.removeItem("znotex_token");
  $("chat").classList.add("hidden");
  $("auth").classList.remove("hidden");
});

$("user-search-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try { await searchUsers($("user-search").value); } catch (error) { setStatus(error.message, true); }
});
if (token) showChat();
