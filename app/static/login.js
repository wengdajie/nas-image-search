"use strict";
const field = id => document.getElementById(id);
const form = field("account-form");
let signup = false;
fetch("/api/account").then(r => r.json()).then(info => {
  field("auth-switch").hidden = !info.registration;
  if (!info.configured) field("auth-feedback").textContent = "请先在 Docker 项目中配置 NAS_ADMIN_USERNAME 和 NAS_ADMIN_PASSWORD。";
}).catch(() => { field("auth-feedback").textContent = "暂时无法连接服务器。"; });
field("auth-switch").onclick = () => {
  signup = !signup;
  form.elements.password.autocomplete = signup ? "new-password" : "current-password";
  field("auth-title").textContent = signup ? "注册内部账号" : "内部工作台登录";
  field("auth-submit").textContent = signup ? "注册并登录" : "登录";
  field("auth-switch").textContent = signup ? "返回登录" : "注册内部账号";
  field("auth-feedback").textContent = "";
};
form.onsubmit = async event => {
  event.preventDefault();
  field("auth-submit").disabled = true;
  try {
    const response = await fetch("/api/account/" + (signup ? "register" : "login"), {
      method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(Object.fromEntries(new FormData(form)))
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error);
    location.replace("/");
  } catch (error) { field("auth-feedback").textContent = error.message; }
  finally { field("auth-submit").disabled = false; }
};
