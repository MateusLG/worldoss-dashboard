/* World OSS — painel: pedidos, clientes (CRM), cupons e visão geral. */
(function () {
  "use strict";

  var $ = function (id) { return document.getElementById(id); };
  var STATUS = { paid: ["Pago", "ok"], awaiting_payment: ["Aguardando", "warn"], expired: ["Expirado", "off"], failed: ["Recusado", "bad"], cancelled: ["Cancelado", "off"] };
  var FUL = { pending: ["A separar", "warn"], preparing: ["Separando", "info"], shipped: ["Enviado", "info"], delivered: ["Entregue", "ok"] };
  var FUL_HAND = { pending: ["A separar", "warn"], preparing: ["Separando", "info"], shipped: ["Saiu para entrega", "info"], delivered: ["Entregue", "ok"] };
  var PAY = { pix: "Pix", card: "Cartão", boleto: "Boleto" };
  var SEG = { new: "Novos", repeat: "Recorrentes", vip: "VIP", lost: "Não finalizaram", inactive: "Inativos" };
  var SEG_HINT = {
    new: "Compraram uma vez. Bom público para um cupom de segunda compra.",
    repeat: "Compraram duas vezes ou mais.",
    vip: "Gastaram R$ 450 ou mais no total.",
    lost: "Fizeram pedido mas nunca pagaram (Pix vencido, recusado ou cancelado). Vale um contato.",
    inactive: "Não compram há mais de 90 dias.",
    opt_in: "Aceitaram receber promoções. Só esta lista pode receber campanhas."
  };
  var KSTATUS = { active: ["Ativo", "ok"], scheduled: ["Agendado", "info"], expired: ["Expirado", "off"], exhausted: ["Esgotado", "off"], inactive: ["Desativado", "off"] };

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function brl(v) { return Number(v || 0).toLocaleString("pt-BR", { style: "currency", currency: "BRL" }); }
  function brl0(v) { return Number(v || 0).toLocaleString("pt-BR", { style: "currency", currency: "BRL", maximumFractionDigits: 0 }); }
  function dt(s, withTime) {
    if (!s) return "—";
    var d = new Date(s);
    return d.toLocaleDateString("pt-BR", { day: "2-digit", month: "2-digit", year: withTime ? undefined : "2-digit" }) +
      (withTime ? " " + d.toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit" }) : "");
  }
  function pill(map, k) { var v = map[k] || [k, "off"]; return '<span class="pill ' + v[1] + '">' + esc(v[0]) + "</span>"; }
  function cpfFmt(c) { return c && c.length === 11 ? c.replace(/(\d{3})(\d{3})(\d{3})(\d{2})/, "$1.$2.$3-$4") : c; }
  function waLink(phone, msg) {
    var d = String(phone || "").replace(/\D/g, "");
    if (d.length === 10 || d.length === 11) d = "55" + d;
    return "https://wa.me/" + d + "?text=" + encodeURIComponent(msg);
  }
  function firstName(n) { return String(n || "").split(" ")[0]; }
  function debounce(fn, ms) { var t; return function () { clearTimeout(t); t = setTimeout(fn, ms); }; }
  function toLocalInput(iso) {
    if (!iso) return "";
    var d = new Date(iso), p = function (n) { return String(n).padStart(2, "0"); };
    return d.getFullYear() + "-" + p(d.getMonth() + 1) + "-" + p(d.getDate()) + "T" + p(d.getHours()) + ":" + p(d.getMinutes());
  }
  function fromLocalInput(v) { return v ? new Date(v).toISOString() : null; }

  function toast(msg, bad) {
    var t = $("toast");
    t.textContent = msg;
    t.classList.toggle("bad", !!bad);
    t.classList.add("on");
    clearTimeout(toast.t);
    toast.t = setTimeout(function () { t.classList.remove("on"); }, 2600);
  }

  /* ---------- API ---------- */
  function api(path, opts) {
    opts = opts || {};
    var init = { method: opts.method || "GET", credentials: "same-origin", headers: {} };
    if (opts.body !== undefined) { init.headers["Content-Type"] = "application/json"; init.body = JSON.stringify(opts.body); }
    return fetch("/api/admin" + path, init).then(function (r) {
      if (r.status === 401) { showLogin(); throw new Error("Faça login."); }
      return r.json().catch(function () { return {}; }).then(function (data) {
        if (!r.ok) {
          var msg = typeof data.detail === "string" ? data.detail : "Não deu certo. Confira os campos.";
          throw new Error(msg);
        }
        return data;
      });
    });
  }
  function fail(e) { toast(e.message, true); }

  /* ---------- login ---------- */
  function showLogin() { $("app").hidden = true; $("login").hidden = false; closeDrawer(); setTimeout(function () { $("pw").focus(); }, 30); }
  function showApp() { $("login").hidden = true; $("app").hidden = false; route(); }
  $("login-form").addEventListener("submit", function (e) {
    e.preventDefault();
    $("login-err").textContent = "";
    fetch("/api/admin/login", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ password: $("pw").value }) })
      .then(function (r) { return r.json().then(function (d) { return [r, d]; }); })
      .then(function (x) {
        if (!x[0].ok) { $("login-err").textContent = x[1].detail || "Não foi possível entrar."; return; }
        $("pw").value = "";
        showApp();
      });
  });
  $("logout").addEventListener("click", function () { api("/logout", { method: "POST" }).then(showLogin, showLogin); });

  /* ---------- rotas ---------- */
  var views = ["visao", "pedidos", "clientes", "cupons"];
  function route() {
    var h = location.hash.replace("#", "").split("/");
    var v = views.indexOf(h[0]) >= 0 ? h[0] : "visao";
    views.forEach(function (x) { $("v-" + x).hidden = x !== v; });
    document.querySelectorAll(".nav a").forEach(function (a) { a.toggleAttribute("aria-current", a.dataset.view === v); });
    document.title = { visao: "Visão geral", pedidos: "Pedidos", clientes: "Clientes", cupons: "Cupons" }[v] + " | Painel World OSS";
    ({ visao: loadDash, pedidos: loadOrders, clientes: loadCustomers, cupons: loadCoupons })[v]();
    if (h[1]) (v === "pedidos" ? openOrder : v === "clientes" ? openCustomer : function () {})(decodeURIComponent(h[1]));
  }
  window.addEventListener("hashchange", route);

  /* ---------- gaveta ---------- */
  var lastFocus = null;
  function openDrawer(title, html) {
    lastFocus = document.activeElement;
    $("d-title").textContent = title;
    $("d-body").innerHTML = html;
    $("drawer").hidden = false;
    $("scrim").hidden = false;
    document.body.style.overflow = "hidden";
    $("d-x").focus();
  }
  function closeDrawer() {
    if ($("drawer").hidden) return;
    $("drawer").hidden = true;
    $("scrim").hidden = true;
    document.body.style.overflow = "";
    var h = location.hash.split("/");
    if (h.length > 1) history.replaceState(null, "", h[0]);
    if (lastFocus) lastFocus.focus();
  }
  $("d-x").addEventListener("click", closeDrawer);
  $("scrim").addEventListener("click", closeDrawer);
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") closeDrawer(); });

  /* ---------- tooltip ---------- */
  function tipShow(html, x, y) {
    var t = $("tip");
    t.innerHTML = html;
    t.hidden = false;
    var w = t.offsetWidth, hgt = t.offsetHeight;
    t.style.left = Math.min(Math.max(8, x - w / 2), innerWidth - w - 8) + "px";
    t.style.top = Math.max(8, y - hgt - 12) + "px";
  }
  function tipHide() { $("tip").hidden = true; }

  /* ================= VISÃO GERAL ================= */
  var days = 30, dashData = null;
  $("range").addEventListener("click", function (e) {
    var b = e.target.closest("button");
    if (!b) return;
    days = Number(b.dataset.days);
    [].forEach.call(this.children, function (x) { x.setAttribute("aria-checked", x === b); });
    loadDash();
  });

  function delta(cur, prev, money) {
    var c = Number(cur), p = Number(prev);
    if (!p) return '<span class="d">sem base no período anterior</span>';
    var pct = Math.round((c - p) / p * 100);
    var cls = pct > 0 ? "up" : pct < 0 ? "dn" : "";
    return '<span class="d"><b class="' + cls + '">' + (pct > 0 ? "+" : "") + pct + "%</b> vs. " + (money ? brl0(p) : p) + " antes</span>";
  }

  function loadDash() {
    api("/dashboard?days=" + days).then(function (d) {
      dashData = d;
      var k = d.kpis, p = d.previous;
      $("kpis").innerHTML = [
        ["Receita paga", brl0(k.revenue), delta(k.revenue, p.revenue, true)],
        ["Pedidos pagos", k.paid_orders, delta(k.paid_orders, p.paid_orders)],
        ["Ticket médio", brl0(k.avg_ticket), delta(k.avg_ticket, p.avg_ticket, true)],
        ["Peças vendidas", k.pieces, delta(k.pieces, p.pieces)],
        ["Pedidos que viraram pagamento", k.conversion + "%", '<span class="d">' + k.paid_orders + " de " + k.orders + " pedidos</span>"],
        ["Descontos concedidos", brl0(k.discount), '<span class="d">em pedidos pagos</span>']
      ].map(function (x) { return '<div class="kpi"><div class="k">' + x[0] + '</div><div class="v">' + x[1] + "</div>" + x[2] + "</div>"; }).join("");
      $("rev-total").textContent = brl(k.revenue) + " em " + (days === 365 ? "12 meses" : days + " dias");
      drawColumns($("ch-rev"), d.series);

      var ts = d.to_ship, total = ts.pending + ts.preparing + ts.shipped;
      $("nb-ship").hidden = !(ts.pending + ts.preparing);
      $("nb-ship").textContent = ts.pending + ts.preparing;
      $("ship").innerHTML = [["pending", "A separar"], ["preparing", "Separando"], ["shipped", "Enviados, a caminho"]].map(function (x) {
        return '<a href="#pedidos" data-ful="' + x[0] + '"><span>' + x[1] + "</span><b>" + ts[x[0]] + "</b></a>";
      }).join("") + (total ? "" : '<p class="none">Nada pendente. Tudo despachado.</p>');
      var st = d.status, all = Object.keys(st).reduce(function (a, s) { return a + st[s]; }, 0);
      $("funnel").innerHTML = all ? '<div class="funnel">' + ["paid", "awaiting_payment", "expired", "failed", "cancelled"].filter(function (s) { return st[s]; }).map(function (s) {
        return "<div><span>" + STATUS[s][0] + "</span><b>" + st[s] + "</b></div>";
      }).join("") + "</div>" : '<p class="none">Nenhum pedido no período.</p>';

      var em = d.emails;
      var test = em.provider === "console";
      $("emails").innerHTML = '<div class="funnel"><div><span>' + (test ? "Registrados" : "Enviados") + ' no período</span><b>' + em.sent + "</b></div><div><span>Na fila</span><b>" + em.queued + '</b></div><div><span>Falharam</span><b style="color:' + (em.failed ? "var(--bad)" : "inherit") + '">' + em.failed + "</b></div></div>" +
        (em.provider === "console" ? '<p class="warnbox" style="margin-top:12px">Modo de teste: os e-mails ficam registrados aqui, mas ainda não saem. Configure o SMTP no .env para enviar.</p>' : "") +
        (em.recent.length ? '<div class="mini" style="margin-top:12px">' + em.recent.map(function (m) {
          return '<a href="#pedidos/' + esc(m.order_id || "") + '"><span>' + esc(m.label) + ' <span class="muted">' + esc(m.to) + "</span></span>" + (test && m.status === "sent" ? '<span class="pill info">Registrado</span>' : pill(ESTATUS, m.status)) + "</a>";
        }).join("") + "</div>" : "");
      hbars($("b-product"), d.by_product, "revenue");
      hbars($("b-coupon"), d.by_coupon, "revenue");
      hbars($("b-size"), d.by_size.map(function (r) { return Object.assign({}, r, { key: r.key.replace(/^M /, "Masc. ").replace(/^F /, "Fem. ") }); }), "count");
      hbars($("b-pay"), d.by_payment.map(function (r) { return Object.assign({}, r, { key: PAY[r.key] || r.key }); }), "revenue");
      hbars($("b-state"), d.by_state.slice(0, 8), "revenue");
    }).catch(fail);
  }
  $("ship").addEventListener("click", function (e) {
    var a = e.target.closest("a[data-ful]");
    if (!a) return;
    $("o-ful").value = a.dataset.ful;
    $("o-status").value = "paid";
  });

  function hbars(el, rows, by) {
    if (!rows.length) { el.innerHTML = '<p class="none">Sem vendas pagas no período.</p>'; return; }
    var max = Math.max.apply(null, rows.map(function (r) { return Number(r[by]); })) || 1;
    el.innerHTML = '<div class="hb">' + rows.map(function (r) {
      var v = Number(r[by]);
      var label = by === "count" ? r.count + (r.count === 1 ? " peça" : " peças") : brl0(r.revenue);
      var sub = by === "count" ? brl0(r.revenue) : r.count + (el.id === "b-product" ? " peças" : " pedidos");
      return '<div class="r" title="' + esc(r.key + " · " + label + " · " + sub) + '"><span class="t">' + esc(r.key) + '</span><span class="n">' + label +
        '</span><span class="bg"><i style="width:' + Math.max(2, v / max * 100) + '%"></i></span></div>';
    }).join("") + "</div>";
  }

  function niceMax(v) {
    if (v <= 0) return 100;
    var p = Math.pow(10, Math.floor(Math.log10(v))), n = v / p;
    return (n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10) * p;
  }
  function drawColumns(el, series) {
    var W = el.clientWidth || 600, H = el.clientHeight || 240, L = 52, B = 26, T = 8;
    var vals = series.map(function (s) { return Number(s.revenue); });
    var max = niceMax(Math.max.apply(null, vals));
    var n = series.length, iw = W - L - 4, ih = H - B - T, step = iw / n;
    var bw = Math.max(2, Math.min(28, step - 2));
    var y = function (v) { return T + ih - v / max * ih; };
    var svg = '<svg viewBox="0 0 ' + W + " " + H + '" role="img" aria-label="Receita paga por dia, ' + n + ' dias"><g class="grid">';
    for (var i = 0; i <= 4; i++) {
      var gv = max / 4 * i, gy = y(gv);
      svg += '<line x1="' + L + '" x2="' + (W - 4) + '" y1="' + gy + '" y2="' + gy + '"/><text class="ax" x="' + (L - 8) + '" y="' + (gy + 4) + '" text-anchor="end">' + (gv >= 1000 ? (gv / 1000).toLocaleString("pt-BR") + " mil" : Math.round(gv)) + "</text>";
    }
    svg += "</g>";
    var every = Math.ceil(n / Math.max(2, Math.floor(iw / 70)));
    series.forEach(function (s, i) {
      var v = Number(s.revenue), x = L + i * step + (step - bw) / 2, top = y(v), h = Math.max(0, T + ih - top);
      svg += '<g data-i="' + i + '"><rect class="hit" x="' + (L + i * step) + '" y="' + T + '" width="' + step + '" height="' + ih + '"/>';
      svg += v > 0
        ? '<path class="bar" d="M' + x + "," + (T + ih) + "V" + (top + Math.min(4, h)) + "q0,-" + Math.min(4, h) + " " + Math.min(4, bw / 2) + ",-" + Math.min(4, h) + "H" + (x + bw - Math.min(4, bw / 2)) + "q" + Math.min(4, bw / 2) + ",0 " + Math.min(4, bw / 2) + "," + Math.min(4, h) + "V" + (T + ih) + 'Z"/>'
        : '<rect class="zero" x="' + x + '" y="' + (T + ih - 1) + '" width="' + bw + '" height="1"/>';
      svg += "</g>";
      if (i % every === 0) {
        var d = s.date.split("-");
        svg += '<text class="ax" x="' + (L + i * step + step / 2) + '" y="' + (H - 6) + '" text-anchor="middle">' + d[2] + "/" + d[1] + "</text>";
      }
    });
    el.innerHTML = svg + "</svg>";
    el.onmousemove = function (e) {
      var g = e.target.closest("g[data-i]");
      [].forEach.call(el.querySelectorAll("g.on"), function (x) { if (x !== g) x.classList.remove("on"); });
      if (!g) { tipHide(); return; }
      g.classList.add("on");
      var s = series[g.dataset.i], d = s.date.split("-");
      tipShow("<b>" + brl(s.revenue) + "</b>" + d[2] + "/" + d[1] + " · " + s.orders + (s.orders === 1 ? " pedido pago" : " pedidos pagos"), e.clientX, e.clientY);
    };
    el.onmouseleave = function () { tipHide(); [].forEach.call(el.querySelectorAll("g.on"), function (x) { x.classList.remove("on"); }); };
  }
  window.addEventListener("resize", debounce(function () { if (dashData && !$("v-visao").hidden) drawColumns($("ch-rev"), dashData.series); }, 150));

  /* ================= PEDIDOS ================= */
  var oPage = 0, O_LIMIT = 50;
  function oQuery() {
    var p = new URLSearchParams();
    [["q", "o-q"], ["status", "o-status"], ["fulfillment", "o-ful"], ["coupon", "o-coupon"]].forEach(function (x) {
      var v = $(x[1]).value.trim();
      if (v) p.set(x[0], v);
    });
    return p;
  }
  function loadOrders() {
    var p = oQuery();
    $("o-csv").href = "/api/admin/orders.csv?" + p.toString();
    p.set("limit", O_LIMIT);
    p.set("offset", oPage * O_LIMIT);
    api("/orders?" + p.toString()).then(function (d) {
      $("o-tbl").tBodies[0].innerHTML = d.orders.map(function (o) {
        return '<tr data-id="' + esc(o.id) + '"><td class="id">' + esc(o.id) + "</td><td>" + dt(o.created_at, true) + "</td><td>" + esc(o.customer_name) + '<span class="sub">' + esc(o.city) + "</span></td>" +
          '<td class="num">' + o.pieces + '</td><td class="num">' + brl(o.total) + (o.coupon ? '<span class="sub">' + esc(o.coupon) + " · −" + brl(o.discount) + "</span>" : "") + "</td>" +
          "<td>" + pill(STATUS, o.status) + '<span class="sub">' + (PAY[o.payment_method] || o.payment_method) + "</span></td><td>" + (o.status === "paid" ? pill(o.hand ? FUL_HAND : FUL, o.fulfillment) + (o.hand ? '<span class="sub">Entrega em mãos</span>' : "") + (o.tracking_code ? '<span class="sub">' + esc(o.tracking_code) + "</span>" : "") : '<span class="muted">—</span>') + "</td></tr>";
      }).join("");
      $("o-empty").hidden = d.total > 0;
      var pages = Math.ceil(d.total / O_LIMIT);
      $("o-pager").innerHTML = d.total ? "<span>" + d.total + (d.total === 1 ? " pedido" : " pedidos") + "</span>" + (pages > 1 ? '<div><button class="btn sm g" data-pg="-1"' + (oPage ? "" : " disabled") + '>Anterior</button><button class="btn sm g" data-pg="1"' + (oPage < pages - 1 ? "" : " disabled") + ">Próxima</button></div>" : "") : "";
    }).catch(fail);
    api("/coupons").then(function (cs) {
      var cur = $("o-coupon").value;
      $("o-coupon").innerHTML = '<option value="">Cupom: todos</option>' + cs.map(function (c) { return '<option value="' + esc(c.code) + '"' + (c.code === cur ? " selected" : "") + ">" + esc(c.code) + "</option>"; }).join("");
    }).catch(function () {});
  }
  $("o-pager").addEventListener("click", function (e) { var b = e.target.closest("[data-pg]"); if (b) { oPage += Number(b.dataset.pg); loadOrders(); } });
  $("o-q").addEventListener("input", debounce(function () { oPage = 0; loadOrders(); }, 250));
  ["o-status", "o-ful", "o-coupon"].forEach(function (id) { $(id).addEventListener("change", function () { oPage = 0; loadOrders(); }); });
  $("o-tbl").addEventListener("click", function (e) { var tr = e.target.closest("tr[data-id]"); if (tr) location.hash = "pedidos/" + tr.dataset.id; });

  function orderMsg(o) {
    var n = firstName(o.customer.name);
    if (o.status !== "paid") return "Oi, " + n + "! Aqui é da World OSS. Vi que o pedido " + o.id + " ficou com o pagamento em aberto. Posso te ajudar a finalizar?";
    if (o.hand && o.fulfillment !== "delivered") return "Oi, " + n + "! Aqui é da World OSS. Sobre o pedido " + o.id + ": vamos combinar a entrega em mãos? Qual o melhor dia, horário e local para você?";
    if (o.fulfillment === "shipped" && o.tracking_code) return "Oi, " + n + "! Seu pedido " + o.id + " da World OSS foi enviado. Código de rastreio: " + o.tracking_code + ". Acompanhe em https://rastreamento.correios.com.br. Oss!";
    if (o.fulfillment === "delivered") return "Oi, " + n + "! Seu rash guard da World OSS chegou? Conta pra gente o que achou. Oss!";
    return "Oi, " + n + "! Recebemos o pagamento do pedido " + o.id + " na World OSS. Já estamos separando sua peça.";
  }

  function openOrder(id) {
    api("/orders/" + encodeURIComponent(id)).then(function (o) {
      var a = o.address, c = o.customer;
      var addr = a.street + ", " + a.number + (a.complement ? " " + a.complement : "") + " — " + a.district + ", " + a.city + "/" + a.state + " — CEP " + a.cep;
      var html =
        '<div class="actions">' + pill(STATUS, o.status) + (o.status === "paid" ? pill(o.hand ? FUL_HAND : FUL, o.fulfillment) : "") + (o.hand ? '<span class="pill info">Entrega em mãos</span>' : "") + '<span class="muted" style="margin-left:auto">' + dt(o.created_at, true) + "</span></div>" +
        '<div class="d-sec"><h3>Itens</h3><div class="lines">' + o.items.map(function (i) {
          return "<div><span>" + i.qty + "× " + esc(i.name) + ' <span class="muted">' + (i.fit === "F" ? "Fem." : "Masc.") + " " + esc(i.size) + "</span></span><span>" + brl(i.unit_price * i.qty) + "</span></div>";
        }).join("") +
        "<div><span class=muted>Subtotal</span><span>" + brl(o.subtotal) + "</span></div>" +
        (Number(o.discount) ? "<div><span class=muted>Cupom " + esc(o.coupon) + "</span><span>−" + brl(o.discount) + "</span></div>" : "") +
        "<div><span class=muted>Frete " + esc((o.shipping_service || {}).name || "") + "</span><span>" + brl(o.shipping_cost) + '</span></div><div class="tot"><span>Total</span><span>' + brl(o.total) + "</span></div></div></div>" +
        '<div class="d-sec"><h3>Cliente</h3><dl class="kv"><dt>Nome</dt><dd>' + esc(c.name) + "</dd><dt>E-mail</dt><dd>" + esc(c.email) + "</dd><dt>CPF</dt><dd>" + esc(cpfFmt(String(c.cpf).replace(/\D/g, ""))) + "</dd><dt>WhatsApp</dt><dd>" + esc(c.phone) +
        "</dd><dt>Promoções</dt><dd>" + (c.marketing_opt_in ? "Aceita receber" : '<span class="muted">Não aceitou</span>') + '</dd></dl><div class="actions" style="margin-top:12px"><a class="btn sm g" href="#clientes/' + encodeURIComponent(o.customer_cpf) + '">Ver no CRM</a><a class="btn sm g" target="_blank" rel="noopener" href="' + esc(waLink(c.phone, orderMsg(o))) + '">Mensagem no WhatsApp</a></div></div>' +
        '<div class="d-sec"><h3>Entrega</h3><p style="font-size:13px">' + esc(addr) + '</p><div class="actions" style="margin-top:10px"><button class="btn sm g" type="button" data-copy="' + esc(c.name + "\n" + addr) + '">Copiar endereço</button></div></div>' +
        '<div class="d-sec"><h3>Pagamento</h3><dl class="kv"><dt>Forma</dt><dd>' + (PAY[o.payment_method] || o.payment_method) + "</dd><dt>ID no provedor</dt><dd>" + esc(o.provider_order_id || "—") + "</dd></dl></div>" +
        (o.status === "paid"
          ? '<div class="d-sec"><h3>Envio</h3><form class="form" id="o-form"><div class="two"><div><label class="lbl" for="f-ful">Etapa</label><select id="f-ful">' +
            Object.keys(FUL).map(function (k) { return '<option value="' + k + '"' + (k === o.fulfillment ? " selected" : "") + ">" + (o.hand ? FUL_HAND : FUL)[k][0] + "</option>"; }).join("") +
            '</select></div><div><label class="lbl" for="f-track">Código de rastreio' + (o.hand ? " (opcional)" : "") + '</label><input id="f-track" value="' + esc(o.tracking_code || "") + '" placeholder="' + (o.hand ? "Não precisa na entrega em mãos" : "AA123456789BR") + '" maxlength="40"></div></div>' +
            '<div><label class="lbl" for="f-note">Anotação interna</label><textarea id="f-note" maxlength="4000" placeholder="Visível só no painel">' + esc(o.admin_note) + '</textarea></div><div class="actions"><button class="btn p" type="submit">Salvar</button></div></form></div>'
          : '<div class="d-sec"><h3>Anotação interna</h3><form class="form" id="o-form"><textarea id="f-note" maxlength="4000">' + esc(o.admin_note) + '</textarea><div class="actions"><button class="btn p" type="submit">Salvar</button>' +
            (o.status !== "cancelled" ? '<button class="btn danger" type="button" id="o-cancel">Cancelar pedido</button>' : "") + "</div></form></div>");
      html += emailsBlock(o.emails || [], o.email_provider === "console");
      openDrawer(o.id, html);
      $("o-form").addEventListener("submit", function (e) {
        e.preventDefault();
        var body = { admin_note: $("f-note").value };
        if ($("f-ful")) { body.fulfillment = $("f-ful").value; body.tracking_code = $("f-track").value; }
        if (body.fulfillment === "shipped" && !o.hand && !body.tracking_code.trim()) { toast("Informe o código de rastreio para marcar como enviado.", true); $("f-track").focus(); return; }
        api("/orders/" + encodeURIComponent(o.id), { method: "PATCH", body: body }).then(function () {
          return api("/emails/process", { method: "POST" }).catch(function () {});
        }).then(function () {
          toast(body.fulfillment === "shipped" && o.fulfillment !== "shipped" ? (o.hand ? "Saiu para entrega. E-mail para combinar a entrega disparado." : "Pedido enviado. E-mail com o rastreio disparado.") : "Pedido atualizado.");
          loadOrders();
          openOrder(o.id);
        }).catch(fail);
      });
      var cancel = $("o-cancel");
      if (cancel) confirmBtn(cancel, "Confirmar cancelamento", function () {
        api("/orders/" + encodeURIComponent(o.id), { method: "PATCH", body: { cancel: true } }).then(function () { toast("Pedido cancelado."); loadOrders(); openOrder(o.id); }).catch(fail);
      });
    }).catch(fail);
  }

  var ESTATUS = { sent: ["Enviado", "ok"], queued: ["Na fila", "warn"], sending: ["Enviando", "info"], failed: ["Falhou", "bad"], skipped: ["Não se aplica", "off"] };
  function emailsBlock(list, testMode) {
    var rows = list.map(function (m) {
      var st = testMode && m.status === "sent" ? '<span class="pill info">Registrado (teste)</span>' : pill(ESTATUS, m.status);
      var when = m.status === "sent" ? dt(m.sent_at, true) : m.status === "queued" ? "sai " + dt(m.send_after, true) : dt(m.created_at, true);
      return '<div class="em"><div><b>' + esc(m.label) + (m.copy ? " (reenvio)" : "") + '</b><span class="muted">' + when + (m.error && m.status !== "skipped" ? " · " + esc(m.error) : "") + "</span></div>" +
        st + '<a class="btn sm g" target="_blank" rel="noopener" href="/api/admin/emails/' + m.id + '/preview">Ver</a>' +
        (m.status === "sent" || m.status === "failed" ? '<button class="btn sm g" type="button" data-resend="' + m.id + '">Reenviar</button>' : "") + "</div>";
    }).join("");
    return '<div class="d-sec"><h3>E-mails ao cliente</h3>' + (rows ? '<div class="ems">' + rows + "</div>" : '<p class="muted" style="font-size:13px">Nenhum e-mail ainda.</p>') +
      '<p class="muted" style="font-size:12px;margin-top:8px">Saem sozinhos quando o pagamento é confirmado e quando você marca o pedido como enviado ou entregue.' +
      (testMode ? " Modo de teste: os e-mails são gerados, mas só saem depois de configurar o SMTP." : "") + "</p></div>";
  }
  document.addEventListener("click", function (e) {
    var b = e.target.closest("[data-resend]");
    if (!b) return;
    b.disabled = true;
    api("/emails/" + b.dataset.resend + "/resend", { method: "POST" }).then(function () {
      return api("/emails/process", { method: "POST" });
    }).then(function () {
      toast("E-mail reenviado.");
      var h = location.hash.split("/");
      if (h[0] === "#pedidos" && h[1]) openOrder(decodeURIComponent(h[1]));
    }).catch(function (err) { b.disabled = false; fail(err); });
  });

  function confirmBtn(btn, label, fn) {
    var orig = btn.textContent, armed = false, t;
    btn.addEventListener("click", function () {
      if (!armed) { armed = true; btn.textContent = label; t = setTimeout(function () { armed = false; btn.textContent = orig; }, 3500); return; }
      clearTimeout(t);
      fn();
    });
  }

  document.addEventListener("click", function (e) {
    var b = e.target.closest("[data-copy]");
    if (!b) return;
    navigator.clipboard.writeText(b.dataset.copy).then(function () { toast("Copiado."); }, function () { toast("Não foi possível copiar.", true); });
  });

  /* ================= CLIENTES ================= */
  var cSeg = "";
  function cQuery() {
    var p = new URLSearchParams();
    if (cSeg === "opt_in") p.set("opt_in", "true"); else if (cSeg) p.set("segment", cSeg);
    var q = $("c-q").value.trim();
    if (q) p.set("q", q);
    return p;
  }
  function loadCustomers() {
    var p = cQuery();
    $("c-csv").href = "/api/admin/customers.csv?" + p.toString();
    api("/customers?" + p.toString()).then(function (d) {
      var cnt = d.counts, all = cSeg ? null : d.total;
      var chips = [["", "Todos", all]].concat(["new", "repeat", "vip", "lost", "inactive"].map(function (s) { return [s, SEG[s], cnt[s] || 0]; }), [["opt_in", "Aceitam promoções", cnt.opt_in || 0]]);
      $("c-seg").innerHTML = chips.map(function (c) {
        return '<button type="button" class="chip" data-seg="' + c[0] + '" aria-pressed="' + (cSeg === c[0]) + '">' + c[1] + (c[2] != null ? "<span>" + c[2] + "</span>" : "") + "</button>";
      }).join("") + d.tags.map(function (t) {
        return '<button type="button" class="chip tag" data-seg="' + esc(t) + '" aria-pressed="' + (cSeg === t) + '">#' + esc(t) + "</button>";
      }).join("");
      $("c-hint").textContent = SEG_HINT[cSeg] || "";
      $("c-tbl").tBodies[0].innerHTML = d.customers.map(function (c) {
        return '<tr data-cpf="' + c.cpf + '"><td>' + esc(c.name) + '<span class="sub">' + esc(c.email) + "</span></td><td>" + esc(c.city) + '</td><td class="num">' + c.paid_orders + (c.orders > c.paid_orders ? '<span class="sub">de ' + c.orders + " pedidos</span>" : "") +
          '</td><td class="num">' + brl(c.spent) + '</td><td>' + dt(c.last_at) + "</td><td>" + c.segments.map(function (s) { return '<span class="seg-t ' + s + '">' + SEG[s] + "</span>"; }).join("") +
          c.tags.map(function (t) { return '<span class="seg-t">#' + esc(t) + "</span>"; }).join("") + (c.opt_in ? '<span class="seg-t" title="Aceita receber promoções">✓ promo</span>' : "") + "</td></tr>";
      }).join("");
      $("c-empty").hidden = d.total > 0;
    }).catch(fail);
  }
  $("c-seg").addEventListener("click", function (e) { var b = e.target.closest("[data-seg]"); if (b) { cSeg = b.dataset.seg; loadCustomers(); } });
  $("c-q").addEventListener("input", debounce(loadCustomers, 250));
  $("c-tbl").addEventListener("click", function (e) { var tr = e.target.closest("tr[data-cpf]"); if (tr) location.hash = "clientes/" + tr.dataset.cpf; });

  function openCustomer(cpf) {
    api("/customers/" + encodeURIComponent(cpf)).then(function (c) {
      var tags = c.tags.slice();
      var msg = c.paid_orders
        ? "Oi, " + firstName(c.name) + "! Aqui é da World OSS. Obrigado por treinar com a gente."
        : "Oi, " + firstName(c.name) + "! Aqui é da World OSS. Vi que seu pedido não foi finalizado. Posso te ajudar?";
      var html =
        '<div class="stat3"><div><span>Total gasto</span><b>' + brl0(c.spent) + "</b></div><div><span>Pedidos pagos</span><b>" + c.paid_orders + "</b></div><div><span>Ticket médio</span><b>" + brl0(c.avg_ticket) + "</b></div></div>" +
        '<div class="d-sec"><h3>Contato</h3><dl class="kv"><dt>E-mail</dt><dd>' + esc(c.email) + "</dd><dt>WhatsApp</dt><dd>" + esc(c.phone) + "</dd><dt>CPF</dt><dd>" + cpfFmt(c.cpf) + "</dd><dt>Cidade</dt><dd>" + esc(c.city) +
        "</dd><dt>Cliente desde</dt><dd>" + dt(c.first_at) + "</dd><dt>Cupons usados</dt><dd>" + (c.coupons.length ? esc(c.coupons.join(", ")) : "—") + "</dd><dt>Segmentos</dt><dd>" + (c.segments.map(function (s) { return '<span class="seg-t ' + s + '">' + SEG[s] + "</span>"; }).join("") || "—") + "</dd></dl>" +
        '<div class="actions" style="margin-top:12px"><a class="btn sm g" target="_blank" rel="noopener" href="' + esc(waLink(c.phone, msg)) + '">WhatsApp</a><a class="btn sm g" href="mailto:' + esc(c.email) + '">E-mail</a></div>' +
        (c.opt_in ? "" : '<p class="warnbox" style="margin-top:12px">Este cliente não aceitou receber promoções. Contato só sobre os pedidos dele.</p>') + "</div>" +
        '<div class="d-sec"><h3>Etiquetas</h3><div class="tags" id="tg"></div><p class="help" style="font-size:12px;color:var(--mute);margin-top:6px">Ex.: professor, equipe, academia-x. Viram filtros na lista.</p></div>' +
        '<div class="d-sec"><h3>Anotações</h3><textarea id="c-note" maxlength="4000" placeholder="Preferências, conversa no WhatsApp, academia…">' + esc(c.note) + '</textarea><div class="actions" style="margin-top:10px"><button class="btn p sm" type="button" id="c-save">Salvar</button></div></div>' +
        '<div class="d-sec"><h3>Pedidos</h3><div class="mini">' + c.orders_list.map(function (o) {
          return '<a href="#pedidos/' + esc(o.id) + '"><span><b>' + esc(o.id) + '</b> <span class="muted">' + dt(o.created_at) + "</span></span><span>" + brl(o.total) + " " + pill(STATUS, o.status) + "</span></a>";
        }).join("") + "</div></div>";
      openDrawer(c.name, html);
      function drawTags() {
        $("tg").innerHTML = tags.map(function (t, i) { return '<span class="t">#' + esc(t) + '<button type="button" data-rm="' + i + '" aria-label="Remover ' + esc(t) + '">×</button></span>'; }).join("") +
          '<input id="tg-in" placeholder="+ etiqueta" maxlength="30" aria-label="Nova etiqueta">';
      }
      drawTags();
      $("tg").addEventListener("click", function (e) { var b = e.target.closest("[data-rm]"); if (b) { tags.splice(Number(b.dataset.rm), 1); drawTags(); } });
      $("tg").addEventListener("keydown", function (e) {
        if (e.target.id !== "tg-in" || (e.key !== "Enter" && e.key !== ",")) return;
        e.preventDefault();
        var v = e.target.value.trim().toLowerCase().replace(/\s+/g, "-");
        if (v && tags.indexOf(v) < 0) tags.push(v);
        drawTags();
        $("tg-in").focus();
      });
      $("c-save").addEventListener("click", function () {
        var pending = $("tg-in").value.trim().toLowerCase().replace(/\s+/g, "-");
        if (pending && tags.indexOf(pending) < 0) tags.push(pending);
        api("/customers/" + c.cpf, { method: "PATCH", body: { tags: tags, note: $("c-note").value } }).then(function () { toast("Cliente atualizado."); loadCustomers(); }).catch(fail);
      });
    }).catch(fail);
  }

  /* ================= CUPONS ================= */
  var coupons = [];
  function kindLabel(c) { return c.kind === "percent" ? Number(c.value) + "%" : c.kind === "fixed" ? brl(c.value) : "Frete grátis"; }
  function rulesLabel(c) {
    var r = [];
    if (Number(c.min_subtotal)) r.push("a partir de " + brl0(c.min_subtotal));
    if (c.max_uses) r.push("até " + c.max_uses + " usos");
    return r.join(" · ") || '<span class="muted">sem regras</span>';
  }
  function periodLabel(c) {
    if (!c.starts_at && !c.expires_at) return '<span class="muted">sem validade</span>';
    return (c.starts_at ? dt(c.starts_at, true) : "agora") + " → " + (c.expires_at ? dt(c.expires_at, true) : "sem fim");
  }
  function loadCoupons() {
    api("/coupons").then(function (cs) {
      coupons = cs;
      var act = cs.filter(function (c) { return c.status === "active"; }).length;
      var sum = function (k) { return cs.reduce(function (a, c) { return a + Number(c[k]); }, 0); };
      $("k-kpis").innerHTML = [
        ["Cupons ativos", act, cs.filter(function (c) { return c.status === "scheduled"; }).length + " agendados"],
        ["Pedidos pagos com cupom", sum("paid_orders"), "desde a criação de cada cupom"],
        ["Receita com cupom", brl0(sum("revenue")), "total pago nesses pedidos"],
        ["Desconto concedido", brl0(sum("discount_given")), "quanto as promoções custaram"]
      ].map(function (x) { return '<div class="kpi"><div class="k">' + x[0] + '</div><div class="v">' + x[1] + '</div><span class="d">' + x[2] + "</span></div>"; }).join("");
      $("k-tbl").tBodies[0].innerHTML = cs.map(function (c) {
        var pct = c.max_uses ? Math.min(100, c.uses / c.max_uses * 100) : 0;
        return '<tr data-code="' + esc(c.code) + '"><td class="id">' + esc(c.code) + (c.description ? '<span class="sub" style="font-family:var(--b);letter-spacing:0">' + esc(c.description) + "</span>" : "") + "</td><td>" + kindLabel(c) + "</td><td>" + rulesLabel(c) + "</td><td>" + periodLabel(c) +
          '</td><td><div class="uses"><span class="num">' + c.uses + (c.max_uses ? " / " + c.max_uses : "") + "</span>" + (c.max_uses ? '<span class="bg"><i style="width:' + pct + '%"></i></span>' : "") + '</div></td><td class="num">' + brl(c.revenue) + '<span class="sub">−' + brl(c.discount_given) + " em desconto</span></td><td>" + pill(KSTATUS, c.status) +
          '</td><td><button class="btn sm g" type="button" data-toggle="' + esc(c.code) + '">' + (c.active ? "Desativar" : "Ativar") + "</button></td></tr>";
      }).join("");
      $("k-empty").hidden = cs.length > 0;
    }).catch(fail);
  }
  $("k-tbl").addEventListener("click", function (e) {
    var t = e.target.closest("[data-toggle]");
    if (t) {
      e.stopPropagation();
      var c = coupons.find(function (x) { return x.code === t.dataset.toggle; });
      api("/coupons/" + encodeURIComponent(c.code), { method: "PATCH", body: { active: !c.active } }).then(function () { toast(c.active ? "Cupom desativado." : "Cupom ativado."); loadCoupons(); }).catch(fail);
      return;
    }
    var tr = e.target.closest("tr[data-code]");
    if (tr) couponForm(coupons.find(function (x) { return x.code === tr.dataset.code; }));
  });
  $("k-new").addEventListener("click", function () { couponForm(null); });

  function genCode() {
    var a = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789", s = "OSS";
    for (var i = 0; i < 5; i++) s += a[Math.floor(Math.random() * a.length)];
    return s;
  }
  var PRESETS = [
    { label: "Relâmpago 24h", kind: "percent", value: 15, hours: 24, desc: "Promoção relâmpago de 24 horas" },
    { label: "Frete grátis acima de R$ 300", kind: "free_shipping", min: 300, desc: "Frete grátis a partir de 2 peças" },
    { label: "Segunda compra", kind: "percent", value: 10, desc: "Para quem já comprou uma vez" },
    { label: "Equipe (5+ peças)", kind: "percent", value: 15, min: 750, desc: "Pedido de equipe ou academia" },
    { label: "Influenciador", kind: "percent", value: 10, uses: 50, desc: "Cupom de parceiro" }
  ];

  function couponForm(c) {
    var edit = !!c;
    c = c || { code: "", kind: "percent", value: "10", min_subtotal: "0", max_uses: null, starts_at: null, expires_at: null, description: "", active: true };
    var html =
      (edit ? "" : '<div class="d-sec"><h3>Começar de um modelo</h3><div class="presets">' + PRESETS.map(function (p, i) { return '<button type="button" class="chip" data-preset="' + i + '">' + esc(p.label) + "</button>"; }).join("") + "</div></div>") +
      '<form class="form" id="k-form" novalidate>' +
      '<div class="two"><div><label class="lbl" for="k-code">Código</label><input id="k-code" value="' + esc(c.code) + '" ' + (edit ? "disabled" : 'required maxlength="40" pattern="[A-Za-z0-9_-]+" autocomplete="off"') + ' style="text-transform:uppercase">' +
      (edit ? "" : '<p class="help"><a href="#" id="k-gen" style="text-decoration:underline">Gerar código</a> · letras, números, - e _</p>') + "</div>" +
      '<div><label class="lbl" for="k-kind">Tipo</label><select id="k-kind"' + (edit ? " disabled" : "") + '><option value="percent">Porcentagem</option><option value="fixed">Valor fixo (R$)</option><option value="free_shipping">Frete grátis</option></select></div></div>' +
      '<div class="two"><div id="k-val-w"><label class="lbl" for="k-val" id="k-val-l">Desconto</label><input id="k-val" type="number" min="0" step="0.01" value="' + Number(c.value) + '"></div>' +
      '<div><label class="lbl" for="k-min">Compra mínima (R$)</label><input id="k-min" type="number" min="0" step="1" value="' + (Number(c.min_subtotal) || "") + '" placeholder="Sem mínimo"><p class="help">Uma peça custa R$ 150.</p></div></div>' +
      '<div class="two"><div><label class="lbl" for="k-start">Começa em</label><input id="k-start" type="datetime-local" value="' + toLocalInput(c.starts_at) + '"><p class="help">Vazio = já vale.</p></div>' +
      '<div><label class="lbl" for="k-end">Termina em</label><input id="k-end" type="datetime-local" value="' + toLocalInput(c.expires_at) + '"><p class="help">Vazio = sem prazo.</p></div></div>' +
      '<div class="two"><div><label class="lbl" for="k-uses">Limite de usos</label><input id="k-uses" type="number" min="1" step="1" value="' + (c.max_uses || "") + '" placeholder="Ilimitado"><p class="help">Conta só pedidos pagos.</p></div>' +
      '<div><label class="lbl" for="k-desc">Nome da promoção</label><input id="k-desc" maxlength="120" value="' + esc(c.description) + '" placeholder="Ex.: Black Friday"><p class="help">Só aparece no painel.</p></div></div>' +
      '<label style="display:flex;gap:10px;align-items:center;font-size:13px"><input type="checkbox" id="k-active"' + (c.active ? " checked" : "") + "> Ativo</label>" +
      '<div class="preview" id="k-prev"></div>' +
      '<div class="actions"><button class="btn p" type="submit">' + (edit ? "Salvar" : "Criar cupom") + "</button>" +
      (edit ? '<button class="btn g" type="button" id="k-share">Copiar texto de divulgação</button><a class="btn g" href="#pedidos" id="k-orders">Ver pedidos</a>' + (c.uses ? "" : '<button class="btn danger" type="button" id="k-del">Apagar</button>') : "") + "</div></form>";
    openDrawer(edit ? c.code : "Novo cupom", html);
    $("k-kind").value = c.kind;

    function read() {
      return {
        code: $("k-code").value.trim().toUpperCase(),
        kind: $("k-kind").value,
        value: $("k-kind").value === "free_shipping" ? "0" : String($("k-val").value || "0"),
        min_subtotal: String($("k-min").value || "0"),
        max_uses: $("k-uses").value ? Number($("k-uses").value) : null,
        starts_at: fromLocalInput($("k-start").value),
        expires_at: fromLocalInput($("k-end").value),
        description: $("k-desc").value.trim(),
        active: $("k-active").checked
      };
    }
    function shareText(b) {
      var what = b.kind === "percent" ? Number(b.value) + "% de desconto" : b.kind === "fixed" ? brl(b.value) + " de desconto" : "frete grátis";
      return "Cupom " + b.code + ": " + what + " nos rash guards da World OSS" + (Number(b.min_subtotal) ? " em compras a partir de " + brl0(b.min_subtotal) : "") +
        (b.expires_at ? ", até " + dt(b.expires_at, true) : "") + (b.max_uses ? ". Só " + b.max_uses + " usos" : "") + ". worldoss.com.br";
    }
    function preview() {
      var b = read(), fs = b.kind === "free_shipping";
      $("k-val-w").style.visibility = fs ? "hidden" : "visible";
      $("k-val-l").textContent = b.kind === "percent" ? "Desconto (%)" : "Desconto (R$)";
      var ex = 300, disc = b.kind === "percent" ? ex * Number(b.value) / 100 : b.kind === "fixed" ? Math.min(Number(b.value), ex) : 0;
      $("k-prev").innerHTML = "<b>Como o cliente vê:</b> " + esc(shareText(Object.assign({}, b, { code: b.code || "CODIGO" }))) +
        (fs ? "" : "<br><b>Exemplo:</b> 2 peças (" + brl(ex) + ") saem por " + brl(ex - disc) + " + frete.");
    }
    $("k-form").addEventListener("input", preview);
    $("k-form").addEventListener("change", preview);
    preview();

    var gen = $("k-gen");
    if (gen) gen.addEventListener("click", function (e) { e.preventDefault(); $("k-code").value = genCode(); preview(); });
    $("d-body").querySelectorAll("[data-preset]").forEach(function (b) {
      b.addEventListener("click", function () {
        var p = PRESETS[b.dataset.preset];
        $("k-kind").value = p.kind;
        $("k-val").value = p.value || 0;
        $("k-min").value = p.min || "";
        $("k-uses").value = p.uses || "";
        $("k-start").value = p.hours ? toLocalInput(new Date().toISOString()) : "";
        $("k-end").value = p.hours ? toLocalInput(new Date(Date.now() + p.hours * 3600e3).toISOString()) : "";
        $("k-desc").value = p.desc;
        if (!$("k-code").value) $("k-code").value = genCode();
        preview();
      });
    });

    $("k-form").addEventListener("submit", function (e) {
      e.preventDefault();
      var b = read();
      if (!edit && !/^[A-Z0-9_-]{2,40}$/.test(b.code)) { toast("Código: de 2 a 40 letras, números, - ou _.", true); $("k-code").focus(); return; }
      var req = edit
        ? api("/coupons/" + encodeURIComponent(c.code), { method: "PATCH", body: { value: b.value, min_subtotal: b.min_subtotal, max_uses: b.max_uses, starts_at: b.starts_at, expires_at: b.expires_at, description: b.description, active: b.active } })
        : api("/coupons", { method: "POST", body: b });
      req.then(function () { toast(edit ? "Cupom salvo." : "Cupom " + b.code + " criado."); closeDrawer(); loadCoupons(); }).catch(fail);
    });
    if (edit) {
      $("k-share").addEventListener("click", function () {
        navigator.clipboard.writeText(shareText(read())).then(function () { toast("Texto copiado."); }, function () { toast("Não foi possível copiar.", true); });
      });
      $("k-orders").addEventListener("click", function () {
        closeDrawer();
        $("o-status").value = "";
        $("o-ful").value = "";
        $("o-q").value = "";
        oCouponPending = c.code;
      });
      var del = $("k-del");
      if (del) confirmBtn(del, "Confirmar exclusão", function () {
        api("/coupons/" + encodeURIComponent(c.code), { method: "DELETE" }).then(function () { toast("Cupom apagado."); closeDrawer(); loadCoupons(); }).catch(fail);
      });
    }
  }
  // O select de cupom dos pedidos é preenchido depois do carregamento; guarda a escolha.
  var oCouponPending = "";
  var _loadOrders = loadOrders;
  loadOrders = function () {
    if (oCouponPending) {
      var sel = $("o-coupon");
      if (![].some.call(sel.options, function (o) { return o.value === oCouponPending; })) sel.insertAdjacentHTML("beforeend", '<option value="' + esc(oCouponPending) + '">' + esc(oCouponPending) + "</option>");
      sel.value = oCouponPending;
      oCouponPending = "";
    }
    _loadOrders();
  };

  /* ---------- início ---------- */
  fetch("/api/admin/me", { credentials: "same-origin" }).then(function (r) {
    if (r.status === 503) {
      $("login").hidden = false;
      $("login-form").innerHTML = '<img src="logo.png" alt="World OSS" width="1460" height="417"><h1>Painel desligado</h1><p class="muted">Defina ADMIN_PASSWORD no .env do backend e reinicie o servidor.</p>';
      return;
    }
    if (r.ok) showApp(); else showLogin();
  });
})();
