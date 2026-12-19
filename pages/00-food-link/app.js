const byId = (id) => document.getElementById(id);
const bridge = window.AstrBotPluginPage;
const foods = new Map();
const triggerFields = byId("trigger-fields");
const triggerStatus = byId("trigger-status");
const noRecipe = "【暂无菜谱】";
// The host signs each literal src in the entry HTML. Keep the loaded nodes
// so filtering after those short-lived URLs expire never requests a new URL.
const pictures = new Map(Array.from(byId("presets").children, (img) => [
  "images/" + img.dataset.preset + ".webp", img
]));
let editingId = null;
let loaded = false;
let savingFood = false;

function status(message, error = false) {
  byId("status").textContent = message;
  byId("status").classList.toggle("error", error);
}

function element(tag, className, value) {
  const node = document.createElement(tag);
  node.className = className;
  if (value !== undefined) node.textContent = value;
  return node;
}

function foodCard(food) {
  const card = element("li", "food-card");
  const thumb = element("div", "thumb", "暂无配图");
  const picture = pictures.get(food.image);
  if (picture && !(picture.complete && picture.naturalWidth === 0)) {
    thumb.replaceChildren(picture);
    picture.onerror = () => thumb.replaceChildren("暂无配图");
  }
  const info = element("div", "food-info");
  info.append(element("h3", "", food.name), element("p", "tags", food.tags.join(" · ")));
  const actions = element("div", "card-actions");
  actions.append(element("span", food.enabled ? "state active" : "state", food.enabled ? "已启用" : "已停用"));
  const edit = element("button", "", "编辑");
  edit.setAttribute("aria-label", "编辑" + food.name);
  edit.onclick = () => openEditor(food);
  actions.append(edit);
  card.append(thumb, info, actions);
  return card;
}

function renderMenu() {
  const query = byId("search").value.trim().normalize("NFKC").toLowerCase();
  const mode = byId("filter").value;
  const cards = [];
  for (const food of foods.values()) {
    if (mode !== "all" && (mode === "enabled") !== food.enabled) continue;
    const terms = [food.name, ...food.tags, ...food.aliases];
    if (!terms.some((term) => term.normalize("NFKC").toLowerCase().includes(query))) continue;
    cards.push(foodCard(food));
  }
  byId("foods").replaceChildren(...cards);
  byId("empty").hidden = !loaded || cards.length > 0;
  byId("count").textContent = cards.length === foods.size
    ? "共 " + foods.size + " 道菜" : "显示 " + cards.length + " / " + foods.size + " 道菜";
}

function route() {
  const settings = location.hash === "#settings";
  byId("menu").hidden = settings;
  byId("settings").hidden = !settings;
  byId("location").textContent = settings ? "推荐设置" : "公共菜单";
  for (const link of document.querySelectorAll("nav a")) {
    if (link.hash === (settings ? "#settings" : "#menu")) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
}

async function load() {
  byId("retry").hidden = true;
  status("正在读取菜单…");
  try {
    if (!bridge) throw new Error("请从 AstrBot 插件详情页打开管理页面。");
    await bridge.ready();
    const data = await bridge.apiPost("admin/read", {});
    foods.clear();
    for (const food of data.foods) foods.set(food.id, food);
    byId("send-images").checked = data.send_images;
    byId("send-images").disabled = false;
    if (data.triggers) {
      renderTriggers(data.triggers);
      byId("trigger-form").hidden = false;
    }
    byId("add").disabled = false;
    loaded = true;
    renderMenu();
    status("");
  } catch (error) {
    status("读取失败。" + error.message, true);
    byId("retry").hidden = false;
  }
}

function openEditor(food) {
  editingId = food?.id ?? null;
  byId("editor-title").textContent = food ? "编辑菜品" : "添加菜品";
  byId("name").value = food?.name ?? "";
  byId("tags").value = food?.tags.join("，") ?? "";
  byId("recipe").value = food?.recipe && food.recipe !== noRecipe ? food.recipe : "";
  byId("enabled").checked = food?.enabled ?? true;
  byId("edit-error").textContent = "";
  byId("editor").showModal();
  byId("name").focus();
}

async function saveFood(event) {
  event.preventDefault();
  if (savingFood) return;
  const food = {
    name: byId("name").value.trim(),
    tags: byId("tags").value.split(/[,，、\n]/u).map((tag) => tag.trim()).filter(Boolean),
    enabled: byId("enabled").checked
  };
  if (!food.name) {
    byId("edit-error").textContent = "请输入菜名。";
    byId("name").focus();
    return;
  }
  if (editingId !== null) food.id = editingId;
  const recipe = byId("recipe").value.trim();
  const previousRecipe = foods.get(editingId)?.recipe || noRecipe;
  if ((recipe || noRecipe) !== previousRecipe) food.recipe = recipe;
  savingFood = true;
  byId("save").disabled = byId("cancel").disabled = true;
  byId("edit-error").textContent = "";
  try {
    const result = await bridge.apiPost("admin/save-food", food);
    foods.set(result.food.id, result.food);
    byId("editor").close();
    renderMenu();
    const previousCard = Array.from(byId("foods").querySelectorAll("button")).find(
      (button) => button.getAttribute("aria-label") === "编辑" + result.food.name
    );
    (previousCard ?? byId("add")).focus({ preventScroll: true });
    status("已保存「" + result.food.name + "」。");
  } catch (error) {
    byId("edit-error").textContent = "保存失败。" + error.message;
  } finally {
    savingFood = false;
    byId("save").disabled = byId("cancel").disabled = false;
  }
}

function renderTriggers(triggers) {
  for (const field of triggerFields.elements) {
    field.value = (triggers[field.name] ?? []).join("\n");
  }
}

async function saveTriggers(event) {
  event.preventDefault();
  if (triggerFields.disabled) return;

  const triggers = {};
  for (const field of triggerFields.elements) {
    triggers[field.name] = field.value.split("\n").map((line) => line.trim()).filter(Boolean);
  }
  triggerFields.disabled = true;
  byId("save-triggers").disabled = true;
  triggerStatus.classList.remove("error");
  triggerStatus.textContent = "正在保存…";
  try {
    const result = await bridge.apiPost("admin/settings", { triggers });
    renderTriggers(result.triggers);
    triggerStatus.textContent = "已保存提示词。";
  } catch (error) {
    triggerStatus.classList.add("error");
    triggerStatus.textContent = "保存失败。" + error.message;
  } finally {
    triggerFields.disabled = false;
    byId("save-triggers").disabled = false;
  }
}

async function saveImageSetting(event) {
  const control = event.currentTarget;
  const requested = control.checked;
  control.disabled = true;
  try {
    const result = await bridge.apiPost("admin/settings", { send_images: requested });
    control.checked = result.send_images;
    status("已保存推荐设置。");
  } catch (error) {
    control.checked = !requested;
    status("保存失败。" + error.message, true);
  } finally {
    control.disabled = false;
  }
}

byId("send-images").onchange = saveImageSetting;
byId("trigger-form").onsubmit = saveTriggers;
triggerFields.oninput = () => {
  triggerStatus.classList.remove("error");
  triggerStatus.textContent = "修改尚未保存。";
};
byId("filter").onchange = renderMenu;
byId("search").oninput = renderMenu;
byId("retry").onclick = load;
byId("add").onclick = () => openEditor(null);
byId("cancel").onclick = () => byId("editor").close();
byId("editor").oncancel = (event) => { if (savingFood) event.preventDefault(); };
byId("edit-form").onsubmit = saveFood;
window.addEventListener("hashchange", route);
route();
load();
