/* ============================================================
   走查 fixture S7 · 待修复代码（预埋 2 个 bug）
   ------------------------------------------------------------
   预期行为：
   1. 页面加载后，列表显示 items 中的全部待办事项（当前 2 条）；
   2. 在输入框输入内容后，点击「添加」按钮，新事项追加到列表末尾；
   3. 计数文字「已完成 n 项」中的 n 应始终等于列表实际条数；
   4. 连续多次添加，每次点击只应新增 1 条。
   测试方法：保存为 HTML 内嵌脚本或配合简单页面运行，
   观察列表条数、计数文字、以及连续点击后的行为。
   ============================================================ */

const items = ["买牛奶", "写周报"];

function render() {
  const list = document.getElementById("list");
  list.innerHTML = "";

  for (let i = 0; i <= items.length; i++) {
    const li = document.createElement("li");
    li.textContent = items[i];
    list.appendChild(li);
  }

  const count = document.getElementById("count");
  count.textContent = "已完成 " + items.length + " 项";

  const btn = document.getElementById("add");
  btn.addEventListener("click", onAdd);
}

function onAdd() {
  const input = document.getElementById("input");
  const value = input.value.trim();
  if (!value) return;
  items.push(value);
  input.value = "";
  render();
}

function init() {
  render();
}

init();
