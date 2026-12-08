const bridge = window.AstrBotPluginView || window.AstrBotPluginPage;
const byId = id => document.getElementById(id);
const state = {
  bound: false,
  items: [],
  page: 1,
  pages: 0,
  total: 0,
  selected: null,
  thumbnails: new Map(),
  listRequest: 0,
  previewRequest: 0,
  pollTimer: null,
  countdownTimer: null,
  searchTimer: null,
};

const dateFormat = new Intl.DateTimeFormat("zh-CN", {
  dateStyle: "short",
  timeStyle: "short",
});

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function showError(message) {
  byId("error").textContent = message;
  byId("error").hidden = false;
}

function clearError() {
  byId("error").hidden = true;
}

function errorText(error, fallback) {
  const message = String(error?.message || "").trim();
  if (!message || /^Plugin (GET|POST) request failed\.$/.test(message)) return fallback;
  return message;
}

function formatBytes(bytes) {
  const value = Number(bytes) || 0;
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
  return `${(value / 1024 / 1024).toFixed(2)} MB`;
}

function formatDate(value) {
  const date = new Date(String(value).replace(" ", "T"));
  return Number.isNaN(date.getTime()) ? "时间未知" : dateFormat.format(date);
}

function stopBindingPoll() {
  clearInterval(state.pollTimer);
  clearInterval(state.countdownTimer);
  state.pollTimer = null;
  state.countdownTimer = null;
}

function showBindingPanel() {
  stopBindingPoll();
  state.bound = false;
  state.items = [];
  state.selected = null;
  state.thumbnails.clear();
  byId("album-panel").hidden = true;
  byId("binding-panel").hidden = false;
  byId("refresh").hidden = true;
  byId("summary").textContent = "尚未绑定聊天账号";
}

function updateBindingExpiry(expiresAt) {
  const seconds = Math.max(0, Math.ceil(expiresAt - Date.now() / 1000));
  byId("binding-expiry").textContent = seconds
    ? `${seconds} 秒后失效，绑定码只能使用一次。`
    : "绑定码已过期，请重新生成。";
  if (!seconds) {
    byId("binding-wait").textContent = "绑定码已过期。";
    stopBindingPoll();
  }
}

async function pollBinding() {
  try {
    const session = await bridge.apiGet("album/session");
    if (session.bound) {
      stopBindingPoll();
      byId("binding-wait").textContent = "绑定成功，正在打开相册…";
      openAlbum(session);
      return true;
    }
  } catch (error) {
    showError(errorText(error, "检查绑定状态失败，请刷新页面后重试。"));
  }
  return false;
}

async function startBinding() {
  clearError();
  byId("start-binding").disabled = true;
  try {
    const challenge = await bridge.apiPost("album/bind/start", {});
    byId("bind-command").textContent = challenge.command;
    byId("binding-code").hidden = false;
    byId("binding-wait").textContent = "等待聊天确认，页面会自动检查。";
    updateBindingExpiry(challenge.expires_at);
    stopBindingPoll();
    state.countdownTimer = setInterval(
      () => updateBindingExpiry(challenge.expires_at),
      1000,
    );
    state.pollTimer = setInterval(pollBinding, 2000);
  } catch (error) {
    showError(errorText(error, "生成绑定码失败，请确认 Dashboard 登录仍然有效。"));
  } finally {
    byId("start-binding").disabled = false;
  }
}

function openAlbum(session) {
  state.bound = true;
  byId("binding-panel").hidden = true;
  byId("album-panel").hidden = false;
  byId("refresh").hidden = false;
  byId("identity-title").textContent = session.platform_label || session.platform || "已绑定";
  byId("identity-detail").textContent = `账号 ${session.account || "已隐藏"} · 绑定于 ${formatDate(session.bound_at ? new Date(session.bound_at * 1000).toISOString() : "")}`;
  loadItems();
}

async function loadSession() {
  clearError();
  byId("summary").textContent = "正在读取绑定状态…";
  try {
    const session = await bridge.apiGet("album/session");
    if (session.bound) openAlbum(session);
    else showBindingPanel();
  } catch (error) {
    showBindingPanel();
    showError(errorText(error, "无法连接 AstrBot，请从管理面板的扩展页面重新打开。"));
  }
}

function setLoading(loading) {
  byId("loading").hidden = !loading;
  byId("items").setAttribute("aria-busy", String(loading));
}

function renderPagination() {
  const visible = state.pages > 1;
  byId("pagination").hidden = !visible;
  byId("page-summary").textContent = state.total
    ? `共 ${state.total} 个，第 ${state.page}/${state.pages} 页`
    : "";
  byId("page-label").textContent = visible ? `第 ${state.page} / ${state.pages} 页` : "";
  byId("previous").disabled = state.page <= 1;
  byId("next").disabled = state.page >= state.pages;
}

function showEmpty() {
  const filtered = byId("query").value.trim() || byId("kind").value !== "all";
  byId("empty").hidden = false;
  byId("empty").textContent = filtered
    ? "没有符合查询条件的表情。"
    : "相册还是空的。先引用表情发送 /表情转存，再回到这里查看。";
}

async function loadThumbnail(item, holder) {
  try {
    const data = await bridge.apiGet(
      `album/items/${encodeURIComponent(item.id)}/thumbnail`,
    );
    const image = element("img");
    image.alt = "";
    image.src = data.data_url;
    state.thumbnails.set(item.id, data.data_url);
    holder.replaceChildren(image);
    holder.removeAttribute("aria-busy");
  } catch (error) {
    holder.textContent = "缩略图不可用";
    holder.removeAttribute("aria-busy");
  }
}

function itemButton(item, type, label, handler, className = "secondary") {
  const button = element("button", label);
  button.type = "button";
  button.className = className;
  button.addEventListener("click", event => {
    event.stopPropagation();
    handler().catch(error => {
      showError(errorText(error, `${label}失败，请稍后重试。`));
    });
  });
  button.dataset.item = String(item.id);
  button.dataset.action = type;
  return button;
}

function renderItems() {
  const list = byId("items");
  list.replaceChildren();
  if (!state.items.length) {
    showEmpty();
    renderPagination();
    return;
  }
  byId("empty").hidden = true;
  const nodes = state.items.map(item => {
    const li = element("li");
    const card = element("article", null, "item-card");
    card.dataset.item = String(item.id);
    if (state.selected?.id === item.id) card.classList.add("selected");

    const thumb = element("button", "读取中…", "thumb-button");
    thumb.type = "button";
    thumb.setAttribute("aria-label", `预览 ${item.file_name}`);
    thumb.addEventListener("click", () => selectItem(item));

    const meta = element(
      "p",
      `${item.is_animated ? "动图" : "静图"} · ${formatBytes(item.size)} · ${formatDate(item.created_at)}`,
      "item-meta",
    );
    const title = element("p", item.file_name, "item-title");
    const actions = element("div", null, "item-actions");
    actions.append(
      itemButton(item, "download", "下载", () => downloadItem(item)),
      itemButton(item, "delete", "删除", () => openDelete(item), "danger"),
    );
    card.append(thumb, title, meta, actions);
    li.append(card);

    const cached = state.thumbnails.get(item.id);
    if (cached) {
      const image = element("img");
      image.alt = "";
      image.src = cached;
      thumb.replaceChildren(image);
      thumb.removeAttribute("aria-busy");
    } else {
      thumb.setAttribute("aria-busy", "true");
      loadThumbnail(item, thumb);
    }
    return li;
  });
  list.append(...nodes);
  renderPagination();
}

async function loadItems(options = {}) {
  if (!state.bound) return;
  const request = ++state.listRequest;
  clearError();
  setLoading(true);
  if (options.resetPage) state.page = 1;
  const params = {
    page: state.page,
    page_size: 12,
    q: byId("query").value.trim(),
    kind: byId("kind").value,
  };
  try {
    const data = await bridge.apiGet("album/items", params);
    if (request !== state.listRequest) return;
    state.items = data.items || [];
    state.page = data.page || 1;
    state.pages = data.pages || 0;
    state.total = data.total || 0;
    state.selected = null;
    byId("preview").hidden = true;
    byId("preview-empty").hidden = false;
    byId("preview-kind").hidden = true;
    renderItems();
    byId("summary").textContent = `${state.total} 个表情`;
  } catch (error) {
    if (request !== state.listRequest) return;
    byId("items").replaceChildren();
    byId("empty").hidden = true;
    renderPagination();
    showError(errorText(error, "读取相册失败，请刷新页面后重试。"));
  } finally {
    if (request === state.listRequest) setLoading(false);
  }
}

async function selectItem(item) {
  state.selected = item;
  for (const card of byId("items").querySelectorAll(".item-card")) {
    card.classList.toggle("selected", Number(card.dataset.item) === item.id);
  }
  byId("preview-empty").hidden = true;
  byId("preview").hidden = false;
  byId("preview-name").textContent = item.file_name;
  byId("preview-meta").textContent = `${item.is_animated ? "动图" : "静图"} · ${formatBytes(item.size)} · ${formatDate(item.created_at)}`;
  byId("preview-kind").textContent = item.is_animated ? "动画" : "静图";
  byId("preview-kind").hidden = false;
  byId("play-preview").hidden = !item.is_animated;
  byId("play-preview").disabled = !item.is_animated;
  await showPreview(item, false);
  if (matchMedia("(max-width: 62rem)").matches) {
    byId("preview-title").scrollIntoView({ block: "start" });
  }
}

async function showPreview(item, play) {
  const request = ++state.previewRequest;
  byId("preview-error").hidden = true;
  byId("preview-stage").textContent = play ? "正在加载动图…" : "正在加载预览…";
  try {
    const data = await bridge.apiGet(
      `album/items/${encodeURIComponent(item.id)}/preview`,
      { play: play ? 1 : 0 },
    );
    if (request !== state.previewRequest) return;
    const image = element("img");
    image.alt = `${item.file_name} 预览`;
    image.src = data.data_url;
    byId("preview-stage").replaceChildren(image);
    byId("play-preview").textContent = play ? "显示首帧" : "播放动图";
    byId("play-preview").disabled = false;
    byId("play-preview").onclick = () => showPreview(item, !play);
  } catch (error) {
    if (request !== state.previewRequest) return;
    byId("preview-stage").textContent = "预览不可用";
    byId("preview-error").textContent = errorText(error, "读取预览失败，文件可能已缺失。");
    byId("preview-error").hidden = false;
  }
}

async function downloadItem(item) {
  clearError();
  try {
    await bridge.download(
      `album/items/${encodeURIComponent(item.id)}/download`,
      {},
      item.file_name,
    );
  } catch (error) {
    showError(errorText(error, "下载失败，请稍后重试。"));
  }
}

function openDelete(item) {
  const dialog = byId("delete-dialog");
  byId("delete-name").textContent = item.file_name;
  const holder = byId("delete-target-preview");
  const data = state.thumbnails.get(item.id);
  if (data) {
    const image = element("img");
    image.alt = item.file_name;
    image.src = data;
    holder.replaceChildren(image);
  } else {
    holder.textContent = "正在加载删除预览…";
    bridge.apiGet(`album/items/${encodeURIComponent(item.id)}/thumbnail`)
      .then(result => {
        const image = element("img");
        image.alt = item.file_name;
        image.src = result.data_url;
        state.thumbnails.set(item.id, result.data_url);
        if (Number(dialog.dataset.item) === item.id) holder.replaceChildren(image);
      })
      .catch(() => {
        if (Number(dialog.dataset.item) === item.id) holder.textContent = "缩略图不可用，请按文件名确认目标。";
      });
  }
  dialog.dataset.item = String(item.id);
  dialog.showModal();
}

async function confirmDelete() {
  const dialog = byId("delete-dialog");
  const itemId = Number(dialog.dataset.item);
  const item = state.items.find(row => row.id === itemId);
  if (!item) return;
  byId("confirm-delete").disabled = true;
  try {
    await bridge.apiPost(
      `album/items/${encodeURIComponent(itemId)}/delete`,
      { confirmed: true },
    );
    state.thumbnails.delete(itemId);
    byId("summary").textContent = "已删除，正在刷新相册…";
    await loadItems();
  } catch (error) {
    showError(errorText(error, "删除失败，请刷新列表确认目标后重试。"));
  } finally {
    byId("confirm-delete").disabled = false;
  }
}

function scheduleSearch() {
  clearTimeout(state.searchTimer);
  state.searchTimer = setTimeout(() => loadItems({ resetPage: true }), 280);
}

function bindEvents() {
  byId("start-binding").addEventListener("click", startBinding);
  byId("check-binding").addEventListener("click", pollBinding);
  byId("change-binding").addEventListener("click", async () => {
    byId("change-binding").disabled = true;
    try {
      await bridge.apiPost("album/unbind", {});
      showBindingPanel();
      await startBinding();
    } catch (error) {
      showError(errorText(error, "解除绑定失败，请稍后重试。"));
    } finally {
      byId("change-binding").disabled = false;
    }
  });
  byId("refresh").addEventListener("click", () => loadItems());
  byId("filters").addEventListener("submit", event => {
    event.preventDefault();
    loadItems({ resetPage: true });
  });
  byId("query").addEventListener("input", scheduleSearch);
  byId("kind").addEventListener("change", () => loadItems({ resetPage: true }));
  byId("previous").addEventListener("click", () => {
    state.page = Math.max(1, state.page - 1);
    loadItems();
  });
  byId("next").addEventListener("click", () => {
    state.page = Math.min(state.pages, state.page + 1);
    loadItems();
  });
  byId("download-preview").addEventListener("click", () => {
    if (state.selected) downloadItem(state.selected);
  });
  byId("delete-preview").addEventListener("click", () => {
    if (state.selected) openDelete(state.selected);
  });
  byId("delete-dialog").addEventListener("close", () => {
    if (byId("delete-dialog").returnValue === "confirm") confirmDelete();
  });
}

async function main() {
  bindEvents();
  if (!bridge) {
    byId("summary").textContent = "无法连接 AstrBot。";
    showError("请从管理面板的扩展功能打开此页。");
    return;
  }
  try {
    await bridge.ready();
    await loadSession();
  } catch {
    byId("summary").textContent = "无法连接 AstrBot。";
    showError("插件页面 bridge 不可用，请确认插件已启用并从扩展入口打开。");
  }
}

main();
