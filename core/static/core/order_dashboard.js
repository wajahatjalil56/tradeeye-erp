"use strict";

const dashboard = document.querySelector("#dashboard");
const loginForm = document.querySelector("#login-form");
const signIn = document.querySelector("#sign-in");
const signOut = document.querySelector("#sign-out");
const notice = document.querySelector("#notice");
const orderContent = document.querySelector("#order-content");
const orderStatus = document.querySelector("#order-status");
const orderLines = document.querySelector("#order-lines");
const dateFormatter = new Intl.DateTimeFormat("en-PK", {
    dateStyle: "medium",
    timeStyle: "short",
    timeZone: "Asia/Karachi",
});
const outcomeLabels = {
    draft: "Awaiting review",
    reviewed: "Reviewed",
    rejected: "Rejected",
    confirmed: "Confirmed",
};
const detailFields = ["maker", "reviewer", "review-outcome", "order-kind", "order-created", "order-reference", "order-total"];
let accessToken = "";

function setText(id, value) {
    document.getElementById(id).textContent = value;
}

function titleCase(value) {
    return value.charAt(0).toUpperCase() + value.slice(1);
}

function displayAmount(value) {
    const [integer, fraction] = String(value).split(".");
    const grouped = integer.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
    return fraction === undefined ? grouped : `${grouped}.${fraction}`;
}

function showNotice(message = "") {
    notice.textContent = message;
    notice.hidden = !message;
}

function renderOrder(order) {
    orderStatus.textContent = titleCase(order.status);
    orderStatus.dataset.state = order.status;
    document.getElementById("review-step").dataset.state = order.status;
    setText("maker", order.maker_username || `User #${order.maker}`);
    setText("review-outcome", outcomeLabels[order.status] || titleCase(order.status));
    setText("reviewer", order.reviewer_username || (order.reviewer ? `User #${order.reviewer}` : ""));
    setText("order-kind", titleCase(order.kind));
    setText("order-created", dateFormatter.format(new Date(order.created_at)));
    setText("order-reference", order.reference);
    setText("order-total", displayAmount(order.total));
    const rows = order.lines.map((line) => {
        const row = document.createElement("tr");
        const product = document.createElement("th");
        product.scope = "row";
        product.className = "line-product";
        product.textContent = line.product_name || `Product #${line.product}`;
        row.append(product);
        for (const value of [line.quantity, displayAmount(line.unit_price), displayAmount(line.discount), displayAmount(line.total)]) {
            const cell = document.createElement("td");
            cell.textContent = value;
            row.append(cell);
        }
        return row;
    });
    orderLines.replaceChildren(...rows);
    signIn.hidden = true;
    signOut.hidden = false;
    orderStatus.hidden = false;
    orderContent.hidden = false;
}

async function revokeToken(token) {
    const response = await fetch(dashboard.dataset.logoutUrl, {
        method: "POST",
        headers: { Authorization: `Bearer ${token}` },
        cache: "no-store",
    });
    if (!response.ok && response.status !== 401 && response.status !== 403) {
        throw new Error("Could not end the server session.");
    }
}

loginForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const submit = loginForm.querySelector('button[type="submit"]');
    submit.disabled = true;
    showNotice();
    try {
        const credentials = Object.fromEntries(new FormData(loginForm));
        credentials.tenant = credentials.tenant.trim();
        credentials.username = credentials.username.trim();
        const loginResponse = await fetch(dashboard.dataset.loginUrl, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(credentials),
            cache: "no-store",
        });
        if (!loginResponse.ok) {
            const message = loginResponse.status === 401
                ? "Check your username, password, and tenant."
                : "Sign-in is unavailable. Try again.";
            showNotice(message);
            return;
        }

        const login = await loginResponse.json();
        accessToken = login.access_token;
        if (!accessToken) {
            throw new Error("Missing access token.");
        }
        const orderResponse = await fetch(dashboard.dataset.orderUrl, {
            headers: { Authorization: `Bearer ${accessToken}` },
            cache: "no-store",
        });
        if (!orderResponse.ok) {
            const message = orderResponse.status === 403 || orderResponse.status === 404
                ? "This account cannot view this order."
                : "The order could not be loaded. Try again.";
            showNotice(message);
            return;
        }
        renderOrder(await orderResponse.json());
    } catch {
        showNotice("Could not load the order. Try again.");
    } finally {
        if (!signIn.hidden) {
            if (accessToken) {
                const token = accessToken;
                accessToken = "";
                revokeToken(token).catch(() => {});
            }
            loginForm.elements.password.focus();
        }
        loginForm.elements.password.value = "";
        submit.disabled = false;
    }
});

signOut.addEventListener("click", async () => {
    const token = accessToken;
    accessToken = "";
    orderContent.hidden = true;
    orderStatus.hidden = true;
    orderStatus.textContent = "";
    orderLines.replaceChildren();
    for (const id of detailFields) {
        setText(id, "");
    }
    signOut.hidden = true;
    signIn.hidden = false;
    loginForm.elements.username.focus();
    try {
        await revokeToken(token);
    } catch {
        showNotice("Signed out here. The server session will expire automatically.");
    }
});
