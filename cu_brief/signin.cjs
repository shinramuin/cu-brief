// The parent verifies site sessions over a private pipe, independently of page rendering.
const { chromium } = require(process.argv[2]);
const readline = require('node:readline/promises');
const [chrome, ...sources] = process.argv.slice(3);
const pipe = readline.createInterface({input: process.stdin, terminal: false});
const replies = pipe[Symbol.asyncIterator]();

async function signIn(context, source) {
  const sites = {
    lms: ['https://my.centraluniversity.ru', ['my.centraluniversity.ru','my.cu.ru'], '/api/micro-lms/students/me'],
    time: ['https://time.cu.ru', ['time.cu.ru'], '/api/v4/users/me'],
    mail: ['https://mail.yandex.ru/for/edu.centraluniversity.ru', ['mail.yandex.ru'], '/'],
    yandex: ['https://calendar.yandex.ru', ['calendar.yandex.ru'], '/']
  };
  const [base,hosts,path] = sites[source];
  const page = await context.newPage();
  const agent = await page.evaluate(() => navigator.userAgent);
  await page.goto(base, {waitUntil:'commit',timeout:60000});
  const deadline = Date.now() + 30*60*1000;
  let previousState = '';
  while (Date.now() < deadline && context.pages().length) {
    for (const host of hosts) {
      const origin = 'https://' + host;

      const cookies = await context.cookies(origin + path);
      if (!cookies.length) continue;
      if ((source === 'mail' || source === 'yandex') &&
          !cookies.some(c=>['Session_id','sessionid2'].includes(c.name))) continue;
      const data = {base:origin,agent,cookie:cookies.map(c=>c.name+'='+c.value).join('; ')};
      process.stdout.write(JSON.stringify({source, data})+'\n');
      const line = await replies.next();
      if (line.done) throw new Error('parent exited');
      if (line.value === 'verified') return;
    }
    const current = context.pages().map(tab => {
      try { return hosts.includes(new URL(tab.url()).hostname) ? 'CU site' : 'identity provider'; }
      catch { return 'loading'; }
    }).join(', ');
    if (previousState !== current) {
      process.stderr.write('Sign-in is at '+current+'.\n');
      previousState = current;
    }
    await new Promise(resolve=>setTimeout(resolve,3000));
  }
  throw new Error('window closed or sign-in timed out');
}

async function run() {
  const config = await replies.next();
  if (config.done) throw new Error('parent exited');
  const {proxy} = JSON.parse(config.value);
  const browser = await chromium.launch({
    ...(chrome ? {executablePath: chrome} : {}), headless:false, chromiumSandbox:true,
    ...(proxy ? {proxy:{server:proxy.replace('socks5h:', 'socks5:')}} : {})
  });
  try {
    const context = await browser.newContext();
    for (const source of sources) await signIn(context,source);
  } finally { await browser.close(); pipe.close(); }
}
run().catch(()=>{process.exitCode=1;pipe.close();});
