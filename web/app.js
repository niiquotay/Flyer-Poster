const actionLabels = {
  check: "Setup check",
  preview: "Caption preview",
  "test-publish": "Hidden photo upload test",
  "test-alert": "Test alert",
  publish: "Publish a flyer",
};

const $ = (selector) => document.querySelector(selector);
const modal = $("#confirm-modal");
const resultModal = $("#action-result-modal");
const scheduleModal = $("#schedule-confirm-modal");
const flyerModal = $("#flyer-preview-modal");
const attentionModal = $("#attention-modal");
const toast = $("#toast");
let attentionItems = [];
let pollTimer;
let toastTimer;
let pendingSchedule;
let flyerRequest = 0;
let pages = [];
let savedPageIds = [];
let postsRequest = 0;

const pageNames = (ids) => ids.map((id) => pages.find((page) => page.id === id)?.name || id).join(", ");

function showToast(message) {
  toast.textContent = message;
  toast.classList.add("visible");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.remove("visible"), 3200);
}

function prettyTime(iso) {
  if (!iso) return "â€”";
  return new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" }).format(new Date(iso));
}

async function loadStatus() {
  const banner = $("#status-banner");
  $("#refresh-button").disabled = true;
  try {
    const response = await fetch("/api/status", { cache: "no-store" });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Could not connect to your flyer workspace.");
    const history = !data.history_error;
    $("#connection-title").textContent = history
      ? "Your flyer workspace is connected"
      : "Local folders connected, posting history unavailable";
    $("#connection-detail").textContent = history
      ? `${data.ready} flyer${data.ready === 1 ? "" : "s"} ready Â· ${data.active_images} image${data.active_images === 1 ? "" : "s"} in Active`
      : `Posting history unavailable: ${data.history_error}`;
    $("#stat-ready").textContent = data.ready ?? "â€”";
    $("#stat-active").textContent = data.active_images;
    $("#stat-posted").textContent = data.posted ?? "â€”";
    $("#stat-held").textContent = data.held ?? "â€”";
    $("#stat-check").textContent = data.needs_check ?? "â€”";
    $("#stat-attention").textContent = history ? data.held + data.needs_check : "â€”";
    attentionItems = data.attention || [];
    $("#updated-at").textContent = `UPDATED ${prettyTime(data.updated_at)}`;
    banner.classList.toggle("status-error", !history);
    renderQueue(data.queue, history);
  } catch (error) {
    $("#connection-title").textContent = "Could not load your flyer workspace";
    $("#connection-detail").textContent = error.message;
    $("#updated-at").textContent = "CHECK SETUP";
    banner.classList.add("status-error");
    $("#queue-grid").replaceChildren();
    $("#queue-message").textContent = "The queue could not be loaded.";
    showToast("Workspace data could not be loaded.");
  } finally {
    $("#refresh-button").disabled = false;
  }
}

function openAttentionDetails() {
  const list = $("#attention-list");
  list.replaceChildren();
  $("#attention-empty").hidden = attentionItems.length > 0;
  for (const item of attentionItems) {
    const card = document.createElement("article");
    card.className = "attention-item";
    const title = document.createElement("h3");
    title.textContent = item.name;
    const status = document.createElement("strong");
    status.textContent = item.status === "needs_check" ? "Needs check" : "Held";
    const detail = document.createElement("p");
    detail.textContent = item.detail;
    const next = document.createElement("p");
    next.className = "attention-next";
    next.textContent = item.status === "needs_check"
      ? "Check the Facebook Page for this flyer before retrying. If it is live, resolve the record before posting again; if it is not live, clear the unresolved record to allow a retry."
      : "Review this flyer and its posting history before clearing the hold.";
    const actions = document.createElement("div");
    actions.className = "attention-actions";
    if (item.status === "needs_check") {
      actions.append(
        attentionAction(item, "posted", "Mark posted", true),
        attentionAction(item, "retry", "Clear and retry", true),
      );
    } else {
      actions.append(attentionAction(item, "retry", "Release hold", true));
    }
    card.append(title, status, detail, next, actions);
    list.append(card);
  }
  if (attentionModal.hidden) {
    attentionModal.hidden = false;
    $("#attention-modal-close").focus();
  }
}

function attentionAction(item, resolution, label, needsConfirm = false) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "button button-quiet";
  button.textContent = label;
  button.addEventListener("click", async () => {
    const prompt = resolution === "posted"
      ? `Confirm ${item.name} is visible on Facebook? It will be marked as posted and moved to Posted.`
      : `Clear the attention record for ${item.name} and allow it to be selected for another post?`;
    if (needsConfirm && !window.confirm(prompt)) return;
    button.disabled = true;
    try {
      const response = await fetch("/api/attention/resolve", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: item.id, resolution }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || "Could not resolve this item.");
      await loadStatus();
      openAttentionDetails();
      showToast(data.message);
    } catch (error) {
      button.disabled = false;
      showToast(error.message);
    }
  });
  return button;
}

$("#attention-card").addEventListener("click", openAttentionDetails);
$("#attention-modal-close").addEventListener("click", () => { attentionModal.hidden = true; });
attentionModal.addEventListener("click", (event) => {
  if (event.target === attentionModal) attentionModal.hidden = true;
});

function flyerCard(file) {
  const card = document.createElement("button");
  card.type = "button";
  card.className = "flyer-card";
  card.setAttribute("aria-label", `Preview ${file.name}`);
  const image = document.createElement("img");
  image.src = `/api/flyers/${encodeURIComponent(file.id)}/preview`;
  image.alt = "";
  image.loading = "lazy";
  const name = document.createElement("span");
  name.textContent = file.name;
  card.append(image, name);
  card.addEventListener("click", () => openFlyerPreview(file));
  return card;
}

function renderQueue(queue, history) {
  $("#queue-grid").replaceChildren(...queue.map(flyerCard));
  $("#queue-message").textContent = !queue.length
    ? "No flyers in the queue. Add flyers to the Active folder."
    : history
      ? "Waiting to post. One is picked at random each run."
      : "Showing all Active flyers. Already-posted ones can't be checked.";
}

function setRunning(running) {
  document.querySelectorAll("[data-action], #publish-button").forEach((button) => {
    button.disabled = running;
  });
}

function renderJob(job) {
  const state = $("#run-state");
  const body = $("#activity-body");
  const running = job.status === "running" || job.status === "queued";
  if (!state || !body) {
    setRunning(running);
    return;
  }
  state.className = `run-state ${running ? "running" : job.status}`;
  state.innerHTML = `<span class="run-dot"></span> ${running ? "RUNNING" : (job.status || "idle").toUpperCase()}`;
  setRunning(running);

  if (job.status === "idle") {
    body.innerHTML = '<div class="empty-activity"><strong>No runs yet</strong></div>';
    return;
  }
  const title = actionLabels[job.action] || "Flyer action";
  const output = job.output ? `<pre class="job-output"></pre>` : "";
  body.innerHTML = `<div class="job-content"><div class="job-message"><strong>${title}</strong> Â· ${job.message || ""}${job.finished_at ? ` <span class="banner-time">Â· ${prettyTime(job.finished_at)}</span>` : ""}</div>${output}</div>`;
  const pre = body.querySelector("pre");
  if (pre) pre.textContent = job.output;
  if (job.action === "preview") {
    resultModal.hidden = false;
    $("#action-result-message").textContent = running
      ? "Generating a captionâ€¦"
      : job.status === "succeeded" ? "Caption ready." : job.message || "Preview failed.";
    $("#action-result-output").textContent = job.output || (running ? "" : job.message || "");
  }
}

async function pollJob() {
  try {
    const response = await fetch("/api/job", { cache: "no-store" });
    const job = await response.json();
    renderJob(job);
    if (job.status === "running" || job.status === "queued") {
      pollTimer = setTimeout(pollJob, 1500);
    } else if (job.status === "succeeded") {
      if (job.action === "publish") {
        loadStatus();
        loadPosts();
        showToast(job.message || "Facebook confirmed the post successfully.");
      }
    } else if (job.status === "failed" && job.action === "publish") {
      showToast(job.message || "Facebook did not confirm the post. See run details.");
    }
  } catch {
    showToast("Could not check the run status.");
  }
}

async function runAction(action, confirmed = false) {
  setRunning(true);
  if (action !== "preview") resultModal.hidden = true;
  renderJob({ status: "queued", action, message: "Startingâ€¦" });
  try {
    const response = await fetch("/api/actions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action, confirm_public_post: confirmed }),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Could not start the action.");
    clearTimeout(pollTimer);
    pollJob();
  } catch (error) {
    setRunning(false);
    renderJob({ status: "failed", action, message: error.message, output: "" });
    showToast(error.message);
  }
}

$("#refresh-button").addEventListener("click", loadStatus);

$("#dashboard-search").addEventListener("input", (event) => {
  const query = event.target.value.trim().toLowerCase();
  document.querySelectorAll(".action-row").forEach((button) => {
    button.hidden = !button.textContent.toLowerCase().includes(query);
  });
});

function dateInputValue(date) {
  const local = new Date(date.getTime() - date.getTimezoneOffset() * 60000);
  return local.toISOString().slice(0, 10);
}

function setScheduleMessage(message, isError = false) {
  const node = $("#schedule-message");
  node.textContent = message;
  node.classList.toggle("error", isError);
}

async function loadSchedule() {
  try {
    const response = await fetch("/api/schedule", { cache: "no-store" });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Could not load the schedule.");
    const active = Boolean(data.enabled);
    $("#schedule-state").classList.toggle("active", active);
    $("#schedule-state").innerHTML = `<span class="run-dot"></span> ${active ? "ON" : "OFF"}`;
    $("#schedule-stop").hidden = !active;
    $("#schedule-start").textContent = active
      ? data.legacy ? "Replace legacy schedule" : "Update schedule"
      : "Enable schedule";
    if (Number.isInteger(data.interval_hours)) $("#interval-hours").value = data.interval_hours;
    if (data.end_date) $("#schedule-end-date").value = data.end_date;
    setScheduleMessage(active
      ? data.legacy
        ? `The existing 09:00 and 18:00 schedule is active.${data.next_run ? ` Next run: ${new Date(data.next_run).toLocaleString()}.` : ""}`
        : `Every ${data.interval_hours} hours until ${data.end_date}${data.page_ids ? ` to ${pageNames(data.page_ids)}` : ""}.${data.next_run ? ` Next run: ${new Date(data.next_run).toLocaleString()}.` : ""}`
      : "Posts at least 6 hours apart. The current post will finish if you stop the schedule.");
  } catch (error) {
    setScheduleMessage(error.message, true);
  }
}

$("#schedule-end-date").min = dateInputValue(new Date());
const defaultEndDate = new Date();
defaultEndDate.setDate(defaultEndDate.getDate() + 30);
$("#schedule-end-date").value = dateInputValue(defaultEndDate);

$("#schedule-form").addEventListener("submit", (event) => {
  event.preventDefault();
  if (!event.currentTarget.reportValidity()) return;
  const pageIds = Array.from(document.querySelectorAll("#page-options input:checked"), (input) => input.value);
  if (!pageIds.length) {
    setScheduleMessage("Select at least one Facebook Page.", true);
    return;
  }
  pendingSchedule = {
    interval_hours: Number($("#interval-hours").value),
    end_date: $("#schedule-end-date").value,
    page_ids: pageIds,
  };
  $("#schedule-confirm-summary").textContent =
    `Flyer Studio will post every ${pendingSchedule.interval_hours} hours through ${pendingSchedule.end_date} to: ${pageNames(pageIds)}.`;
  scheduleModal.hidden = false;
  $("#confirm-schedule").focus();
});

function closeScheduleModal() {
  scheduleModal.hidden = true;
  $("#schedule-start").focus();
}

$("#schedule-modal-close").addEventListener("click", closeScheduleModal);
$("#cancel-schedule").addEventListener("click", closeScheduleModal);
scheduleModal.addEventListener("click", (event) => {
  if (event.target === scheduleModal) closeScheduleModal();
});

async function submitSchedule(action, fields = {}) {
  $("#schedule-start").disabled = true;
  $("#schedule-stop").disabled = true;
  setScheduleMessage(action === "start" ? "Enabling the scheduleâ€¦" : "Stopping the scheduleâ€¦");
  try {
    const response = await fetch("/api/schedule", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action, ...fields }),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Could not update the schedule.");
    if (fields.page_ids) savedPageIds = fields.page_ids;
    await loadSchedule();
    showToast(action === "start" ? "Automated posting is enabled." : "Automated posting is stopped.");
  } catch (error) {
    setScheduleMessage(error.message, true);
  } finally {
    $("#schedule-start").disabled = false;
    $("#schedule-stop").disabled = false;
  }
}

$("#confirm-schedule").addEventListener("click", async () => {
  if (!pendingSchedule) return;
  const schedule = pendingSchedule;
  pendingSchedule = undefined;
  closeScheduleModal();
  await submitSchedule("start", schedule);
});
$("#schedule-stop").addEventListener("click", () => submitSchedule("stop"));

function setDriveMessage(message, isError = false) {
  const node = $("#drive-message");
  node.textContent = message;
  node.classList.toggle("error", isError);
}

async function loadFlyers(folder = $("#folder-select").value) {
  const request = ++flyerRequest;
  setDriveMessage("Loading flyersâ€¦");
  try {
    const response = await fetch(`/api/flyers?folder=${encodeURIComponent(folder)}`, { cache: "no-store" });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Could not load flyers.");
    if (request !== flyerRequest) return;
    if (!data.files.length) {
      setDriveMessage("No image flyers in this folder.");
      return;
    }
    setDriveMessage(`${data.files.length} flyer${data.files.length === 1 ? "" : "s"} in ${folder === "active" ? "Active" : "Posted"}.`);
  } catch (error) {
    if (request === flyerRequest) setDriveMessage(error.message, true);
  }
}

async function loadPages() {
  try {
    const response = await fetch("/api/pages", { cache: "no-store" });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Could not load Facebook Pages.");
    pages = data.pages;
    savedPageIds = data.selected;
    $("#page-options").replaceChildren(...pages.map((page) => {
      const label = document.createElement("label");
      const box = document.createElement("input");
      box.type = "checkbox";
      box.value = page.id;
      box.checked = savedPageIds.includes(page.id);
      const name = document.createElement("span");
      name.textContent = `${page.name} (Facebook)`;
      label.append(box, name);
      return label;
    }));
    $("#posts-page").replaceChildren(...pages.map((page) => new Option(page.name, page.id)));
    const current = pages.find((page) => savedPageIds.includes(page.id));
    if (current) $("#posts-page").value = current.id;
    if (!pages.length) {
      $("#page-options").textContent = "No Pages connected. Run get_page_token.py.";
    }
    await Promise.all([loadSchedule(), loadPosts()]);
  } catch (error) {
    $("#page-options").textContent = error.message;
    $("#posts-message").textContent = error.message;
  }
}

function postCard(post) {
  const card = document.createElement("article");
  card.className = "post-card";
  if (post.full_picture) {
    const image = document.createElement("img");
    image.src = post.full_picture;
    image.alt = post.message ? `Flyer image from Facebook post: ${post.message}` : "Flyer image posted to Facebook";
    image.loading = "lazy";
    card.append(image);
  }
  const time = document.createElement("time");
  time.textContent = new Date(post.created_time).toLocaleString();
  const text = document.createElement("p");
  text.textContent = post.message || "(No caption)";
  card.append(time, text);
  if (post.permalink_url?.startsWith("https://www.facebook.com/")) {
    const link = document.createElement("a");
    link.href = post.permalink_url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.textContent = "View on Facebook â†—";
    card.append(link);
  }
  return card;
}

async function loadPosts() {
  const request = ++postsRequest;
  const pageId = $("#posts-page").value;
  const message = $("#posts-message");
  $("#post-grid").replaceChildren();
  message.classList.remove("error");
  if (!pageId) {
    message.textContent = "No Facebook Page connected.";
    return;
  }
  message.textContent = "Loading postsâ€¦";
  try {
    const response = await fetch(`/api/posts?page=${encodeURIComponent(pageId)}`, { cache: "no-store" });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Could not load posts.");
    if (request !== postsRequest) return;
    message.textContent = data.posts.length ? "Latest posts on this Page." : "No posts on this Page yet.";
    $("#post-grid").replaceChildren(...data.posts.map(postCard));
  } catch (error) {
    if (request !== postsRequest) return;
    message.textContent = error.message;
    message.classList.add("error");
  }
}

$("#posts-page").addEventListener("change", loadPosts);
$("#posts-refresh").addEventListener("click", loadPosts);

async function loadDriveFolderNames() {
  try {
    const response = await fetch("/api/folders", { cache: "no-store" });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Could not load local flyer folders.");
    $("#folder-select").options[0].textContent = data.active.name;
    $("#folder-select").options[1].textContent = data.posted.name;
  } catch (error) {
    setDriveMessage(error.message, true);
  }
}

function openFlyerPreview(file) {
  $("#flyer-preview-title").textContent = file.name;
  $("#flyer-preview-image").src = `/api/flyers/${encodeURIComponent(file.id)}/preview`;
  $("#flyer-preview-image").alt = file.name;
  flyerModal.hidden = false;
  $("#flyer-preview-close").focus();
}

function closeFlyerPreview() {
  flyerModal.hidden = true;
  $("#flyer-preview-image").removeAttribute("src");
}

$("#flyer-preview-close").addEventListener("click", closeFlyerPreview);
flyerModal.addEventListener("click", (event) => {
  if (event.target === flyerModal) closeFlyerPreview();
});
$("#folder-select").addEventListener("change", (event) => loadFlyers(event.target.value));
$("#upload-button").addEventListener("click", () => $("#upload-input").click());

function encodeBase64(bytes) {
  let binary = "";
  const chunkSize = 0x8000;
  for (let offset = 0; offset < bytes.length; offset += chunkSize) {
    binary += String.fromCharCode(...bytes.subarray(offset, offset + chunkSize));
  }
  return btoa(binary);
}

$("#upload-input").addEventListener("change", async (event) => {
  const files = Array.from(event.target.files || []);
  event.target.value = "";
  if (!files.length) return;
  const maxBytes = 20 * 1024 * 1024;
  if (files.some((file) => file.size > maxBytes)) {
    showToast("Each flyer must be smaller than 20 MB.");
    return;
  }
  $("#upload-button").disabled = true;
  try {
    for (let index = 0; index < files.length; index += 1) {
      const file = files[index];
      setDriveMessage(`Uploading ${file.name} (${index + 1} of ${files.length})â€¦`);
      const data = encodeBase64(new Uint8Array(await file.arrayBuffer()));
      const response = await fetch("/api/upload", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: file.name, data }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || `Could not upload ${file.name}.`);
    }
    $("#folder-select").value = "active";
    await loadFlyers("active");
    loadStatus();
    showToast(`${files.length} flyer${files.length === 1 ? "" : "s"} uploaded to Active.`);
  } catch (error) {
    setDriveMessage(error.message, true);
  } finally {
    $("#upload-button").disabled = false;
  }
});

$("#result-modal-close").addEventListener("click", () => { resultModal.hidden = true; });
document.querySelectorAll(".nav-link").forEach((link) => {
  link.addEventListener("click", () => {
    document.querySelectorAll(".nav-link").forEach((item) => item.classList.remove("active"));
    link.classList.add("active");
  });
});
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  if (!resultModal.hidden) resultModal.hidden = true;
  if (!scheduleModal.hidden) closeScheduleModal();
  if (!flyerModal.hidden) closeFlyerPreview();
  if (!attentionModal.hidden) attentionModal.hidden = true;
});

loadStatus();
pollJob();
loadPages();
loadDriveFolderNames();
loadFlyers();


$("#view-flyers-button").addEventListener("click", () => {
  $("#folder-select").value = "active";
  loadFlyers("active");
  $("#library").scrollIntoView({ behavior: "smooth", block: "start" });
});
