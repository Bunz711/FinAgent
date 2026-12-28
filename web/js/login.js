const form = document.querySelector('#loginForm');
form.addEventListener('submit', async event => {
  event.preventDefault();
  const submit = form.querySelector('button');
  const msg = document.querySelector('#loginMessage');
  const password = document.querySelector('#password');
  msg.textContent = '';
  submit.disabled = true;
  try {
    const response = await fetch('/api/auth/login', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({username: document.querySelector('#username').value, password: password.value})
    });
    if (response.ok) return location.replace('/');
    msg.textContent = ({
      401: '用户名或密码错误',
      403: '访问地址与服务配置不一致，请联系管理员。',
      429: '尝试次数过多，请稍后再试。'
    })[response.status] || '暂时无法登录，请检查服务配置。';
  } catch {
    msg.textContent = '连接失败，请稍后重试。';
  } finally {
    password.value = '';
    submit.disabled = false;
  }
});
