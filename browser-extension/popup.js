"use strict";

const statusDot = document.getElementById("status-dot");
const statusText = document.getElementById("status-text");
const btnDownloadTab = document.getElementById("btn-download-tab");
const chkFloating = document.getElementById("chk-floating");
const feedback = document.getElementById("feedback");

function setFeedback(text, color = "#38bdf8") {
  feedback.textContent = text;
  feedback.style.color = color;
}

function refreshStatus() {
  chrome.runtime.sendMessage({ type: "status" }, (resp) => {
    if (chrome.runtime.lastError || !resp || !resp.connected) {
      statusDot.classList.remove("online");
      statusText.textContent = "NetDrop PC non connecté";
      return;
    }
    statusDot.classList.add("online");
    const ver = resp.version ? ` (v${resp.version})` : "";
    statusText.textContent = `NetDrop PC connecté${ver}`;
  });
}

chrome.storage.local.get(["showFloatingButton"], (res) => {
  chkFloating.checked = res.showFloatingButton !== false;
});

chkFloating.addEventListener("change", () => {
  chrome.storage.local.set({ showFloatingButton: chkFloating.checked }, () => {
    setFeedback(
      chkFloating.checked ? "Bouton flottant activé." : "Bouton flottant masqué."
    );
  });
});

btnDownloadTab.addEventListener("click", () => {
  btnDownloadTab.disabled = true;
  chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
    const tab = tabs && tabs[0];
    if (!tab || !tab.url || !/^https?:\/\//i.test(tab.url)) {
      btnDownloadTab.disabled = false;
      setFeedback("Onglet non compatible (http/https requis).", "#f59e0b");
      return;
    }
    chrome.runtime.sendMessage(
      {
        type: "enqueue",
        url: tab.url,
        title: tab.title || "",
        source: "popup",
        notifyOnFail: true,
      },
      (resp) => {
        btnDownloadTab.disabled = false;
        if (chrome.runtime.lastError || !resp || !resp.ok) {
          setFeedback(
            (resp && resp.error) || "Ouvrez NetDrop sur votre PC.",
            "#f59e0b"
          );
          return;
        }
        setFeedback("Envoyé à NetDrop PC ✓", "#22c55e");
      }
    );
  });
});

refreshStatus();
