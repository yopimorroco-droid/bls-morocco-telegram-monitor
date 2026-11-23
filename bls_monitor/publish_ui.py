"""Mobile-friendly HTML quick-publish panel served at GET /publish."""

PUBLISH_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>BLS Morocco — Quick Alert Publisher</title>
  <style>
    :root {
      --bg: #0f172a;
      --card: #1e293b;
      --border: #334155;
      --text: #f8fafc;
      --muted: #94a3b8;
      --accent: #22c55e;
      --accent-hover: #16a34a;
      --danger: #ef4444;
      --chip: #0b1220;
      --chip-active: #2563eb;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      padding: 16px;
      display: flex;
      justify-content: center;
    }
    .wrap { width: 100%; max-width: 520px; }
    h1 { font-size: 1.25rem; margin: 0 0 4px; }
    .sub { color: var(--muted); font-size: 0.9rem; margin: 0 0 16px; }
    .card {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 16px;
      margin-bottom: 14px;
    }
    label { display: block; font-size: 0.85rem; color: var(--muted); margin: 12px 0 6px; }
    label:first-child { margin-top: 0; }
    input, select, textarea {
      width: 100%;
      padding: 10px 12px;
      border-radius: 10px;
      border: 1px solid var(--border);
      background: var(--chip);
      color: var(--text);
      font-size: 0.95rem;
    }
    .chips {
      display: grid;
      grid-template-columns: repeat(3, 1fr);
      gap: 8px;
    }
    .chip {
      padding: 10px 8px;
      border-radius: 10px;
      border: 1px solid var(--border);
      background: var(--chip);
      color: var(--text);
      font-weight: 600;
      font-size: 0.9rem;
      cursor: pointer;
    }
    .chip.active {
      background: var(--chip-active);
      border-color: #60a5fa;
    }
    .row { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
    .date-add { display: flex; gap: 8px; }
    .date-add input { flex: 1; }
    .btn-small {
      padding: 10px 14px;
      border-radius: 10px;
      border: 1px solid var(--border);
      background: #334155;
      color: var(--text);
      font-weight: 600;
      cursor: pointer;
      white-space: nowrap;
    }
    .tags { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
    .tag {
      background: #1d4ed8;
      color: #fff;
      padding: 5px 10px;
      border-radius: 999px;
      font-size: 0.85rem;
      display: inline-flex;
      align-items: center;
      gap: 6px;
    }
    .tag button {
      background: none;
      border: none;
      color: #dbeafe;
      cursor: pointer;
      font-weight: 700;
      padding: 0;
    }
    .actions { display: grid; grid-template-columns: 1fr; gap: 10px; margin-top: 16px; }
    .btn-primary {
      width: 100%;
      padding: 13px;
      border: none;
      border-radius: 12px;
      background: var(--accent);
      color: #052e16;
      font-size: 1rem;
      font-weight: 700;
      cursor: pointer;
    }
    .btn-primary:hover { background: var(--accent-hover); }
    .btn-secondary {
      width: 100%;
      padding: 11px;
      border: 1px solid var(--border);
      border-radius: 12px;
      background: transparent;
      color: #fca5a5;
      font-size: 0.92rem;
      font-weight: 600;
      cursor: pointer;
    }
    .status-box {
      margin-top: 12px;
      padding: 10px 12px;
      border-radius: 10px;
      font-size: 0.9rem;
      display: none;
    }
    .status-box.ok { display: block; background: #052e16; border: 1px solid #22c55e; color: #bbf7d0; }
    .status-box.err { display: block; background: #450a0a; border: 1px solid #ef4444; color: #fecaca; }
    .status-box.info { display: block; background: #172554; border: 1px solid #3b82f6; color: #bfdbfe; }
    .hint { font-size: 0.8rem; color: var(--muted); margin-top: 6px; }
    .bls-link { color: #60a5fa; text-decoration: none; font-size: 0.88rem; }
  </style>
</head>
<body>
  <div class="wrap">
    <h1>🚨 BLS Morocco — Alert Publisher</h1>
    <p class="sub">
      Send formatted appointment alerts directly to your Telegram channel.
      <a class="bls-link" href="https://morocco.blsinternational.com/" target="_blank" rel="noopener">Open Official BLS Portal ↗</a>
    </p>

    <div class="card">
      <label for="secret">Webhook Secret (saved on this device only)</label>
      <input id="secret" type="password" placeholder="Enter your WEBHOOK_SECRET" autocomplete="current-password" />

      <label>Center</label>
      <div class="chips" id="centerChips">
        <button type="button" class="chip active" data-center="Casablanca">Casablanca</button>
        <button type="button" class="chip" data-center="Rabat">Rabat</button>
        <button type="button" class="chip" data-center="Tangier">Tangier</button>
        <button type="button" class="chip" data-center="Tetouan">Tetouan</button>
        <button type="button" class="chip" data-center="Nador">Nador</button>
        <button type="button" class="chip" data-center="Agadir">Agadir</button>
      </div>

      <div class="row">
        <div>
          <label for="visaType">Visa Type</label>
          <select id="visaType">
            <option value="Schengen">Schengen</option>
            <option value="National">National</option>
          </select>
        </div>
        <div>
          <label for="category">Category</label>
          <select id="category">
            <option value="Normal">Normal</option>
            <option value="Prime Time">Prime Time</option>
          </select>
        </div>
      </div>

      <div class="row">
        <div>
          <label for="visaSubtype">Visa Subtype</label>
          <input id="visaSubtype" type="text" value="Tourism" placeholder="Tourism, Family, Study..." />
        </div>
        <div>
          <label for="slotCount">Open Slots (optional)</label>
          <input id="slotCount" type="number" min="1" placeholder="e.g. 4" />
        </div>
      </div>

      <label for="datePicker">Available Dates (optional)</label>
      <div class="date-add">
        <input id="datePicker" type="date" />
        <button type="button" class="btn-small" id="addDateBtn">+ Add Date</button>
      </div>
      <div class="tags" id="dateTags"></div>

      <label for="note">Extra Note (optional)</label>
      <input id="note" type="text" placeholder="e.g. Open right now on BLS calendar" />

      <div class="actions">
        <button type="button" class="btn-primary" id="sendOpenBtn">🟢 Send Appointments Available Alert</button>
        <button type="button" class="btn-secondary" id="sendClosedBtn">🔴 Mark Slots Closed (resets cooldown)</button>
      </div>

      <div id="resultBox" class="status-box"></div>
      <div class="hint">Bookmark this page on your phone or browser for 1-tap alerts whenever you spot open dates on BLS.</div>
    </div>
  </div>

  <script>
    const secretEl = document.getElementById("secret");
    const datePickerEl = document.getElementById("datePicker");
    const dateTagsEl = document.getElementById("dateTags");
    const resultBox = document.getElementById("resultBox");
    let selectedCenter = "Casablanca";
    let dates = [];

    const savedSecret = localStorage.getItem("bls_webhook_secret");
    if (savedSecret) secretEl.value = savedSecret;
    secretEl.addEventListener("input", () => {
      localStorage.setItem("bls_webhook_secret", secretEl.value.trim());
    });

    document.querySelectorAll(".chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".chip").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        selectedCenter = btn.dataset.center;
      });
    });

    function renderDates() {
      dateTagsEl.innerHTML = "";
      dates.forEach((d) => {
        const tag = document.createElement("span");
        tag.className = "tag";
        tag.innerHTML = `${d} <button type="button" aria-label="Remove">&times;</button>`;
        tag.querySelector("button").addEventListener("click", () => {
          dates = dates.filter((x) => x !== d);
          renderDates();
        });
        dateTagsEl.appendChild(tag);
      });
    }

    document.getElementById("addDateBtn").addEventListener("click", () => {
      const val = datePickerEl.value;
      if (val && !dates.includes(val)) {
        dates.push(val);
        dates.sort();
        renderDates();
      }
      datePickerEl.value = "";
    });

    function showStatus(kind, msg) {
      resultBox.className = "status-box " + kind;
      resultBox.textContent = msg;
    }

    async function publish(available) {
      const secret = secretEl.value.trim();
      if (!secret) {
        showStatus("err", "Please enter your WEBHOOK_SECRET first.");
        return;
      }

      // Include any date currently selected in the picker
      if (available && datePickerEl.value && !dates.includes(datePickerEl.value)) {
        dates.push(datePickerEl.value);
        dates.sort();
        renderDates();
        datePickerEl.value = "";
      }

      const slotRaw = document.getElementById("slotCount").value.trim();
      const payload = {
        center: selectedCenter,
        visa_type: document.getElementById("visaType").value,
        visa_subtype: document.getElementById("visaSubtype").value.trim() || "Tourism",
        category: document.getElementById("category").value,
        available: available,
        available_dates: available ? dates : [],
        slot_count: available && slotRaw ? parseInt(slotRaw, 10) : null,
        source: "web_publisher",
        note: document.getElementById("note").value.trim() || null
      };

      showStatus("info", "Sending to Telegram...");
      try {
        const resp = await fetch("/webhook/availability", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-Webhook-Secret": secret
          },
          body: JSON.stringify(payload)
        });
        const data = await resp.json();
        if (!resp.ok) {
          showStatus("err", "Error (" + resp.status + "): " + (data.detail || JSON.stringify(data)));
          return;
        }
        const first = (data.results && data.results[0]) || {};
        if (first.error) {
          showStatus("err", "Telegram error: " + first.error);
        } else if (first.notified) {
          showStatus("ok", "✅ Alert sent to Telegram for " + selectedCenter + "!");
        } else {
          showStatus("info", "Recorded (" + (first.reason || "no notification needed") + ").");
        }
      } catch (err) {
        showStatus("err", "Network error: " + err.message);
      }
    }

    document.getElementById("sendOpenBtn").addEventListener("click", () => publish(true));
    document.getElementById("sendClosedBtn").addEventListener("click", () => publish(false));
  </script>
</body>
</html>
"""
