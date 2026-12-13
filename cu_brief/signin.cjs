// The parent verifies site sessions over a private pipe, independently of page rendering.
const { chromium } = require(process.argv[2]);
const readline = require('node:readline/promises');
const [chrome, ...sources] = process.argv.slice(3);
const pipe = readline.createInterface({input: process.stdin, terminal: false});
const replies = pipe[Symbol.asyncIterator]();
// The parent maps these codes to localized guidance. Do not send browser
// exception text, URLs or page contents to the desktop.
const EXIT = {runtime:11, navigation:12, closed:13, timeout:14};
let failure = 1;

async function signIn(context, source) {
  const sites = {
    lms: ['https://my.centraluniversity.ru', ['my.centraluniversity.ru','my.cu.ru'], '/api/micro-lms/students/me'],
    time: ['https://time.cu.ru', ['time.cu.ru'], '/api/v4/users/me'],
    mail: ['https://mail.yandex.ru/for/edu.centraluniversity.ru', ['mail.yandex.ru'], '/'],
    yandex: ['https://calendar.yandex.ru', ['calendar.yandex.ru'], '/']
  };
  const [base,hosts,path] = sites[source];
  // Previously verified tabs can stay open for SSO. Only the current tab and
  // any new identity-provider popups are evidence that sign-in is ongoing.
  const previous = new Set(context.pages());
  const active = () => context.pages().filter(tab => !previous.has(tab));
  failure = EXIT.closed;
  const page = await context.newPage();
  const agent = await page.evaluate(() => navigator.userAgent);
  try {
    await page.goto(base, {waitUntil:'commit',timeout:60000});
  } catch (error) {
    failure = active().length ? EXIT.navigation : EXIT.closed;
    throw error;
  }
  const deadline = Date.now() + 30*60*1000;
  let previousState = '';
  while (Date.now() < deadline && active().length) {
    for (const host of hosts) {
      const origin = 'https://' + host;

      const cookies = await context.cookies(origin + path);
      if (!cookies.length) continue;
      if ((source === 'mail' || source === 'yandex') &&
          !cookies.some(c=>['Session_id','sessionid2'].includes(c.name))) continue;
      const data = {base:origin,agent,cookie:cookies.map(c=>c.name+'='+c.value).join('; ')};
      process.stdout.write(JSON.stringify({source, data})+'\n');
      failure = 1;
      const line = await replies.next();
      if (line.done) throw new Error('parent exited');
      if (line.value === 'verified') return;
      failure = EXIT.closed;
    }
    const current = active().map(tab => {
      try { return hosts.includes(new URL(tab.url()).hostname) ? 'CU site' : 'identity provider'; }
      catch { return 'loading'; }
    }).join(', ');
    if (previousState !== current) {
      process.stderr.write('Sign-in is at '+current+'.\n');
      previousState = current;
    }
    await new Promise(resolve=>setTimeout(resolve,3000));
  }
  failure = active().length ? EXIT.timeout : EXIT.closed;
  throw new Error('sign-in incomplete');
}

async function run() {
  const config = await replies.next();
  if (config.done) throw new Error('parent exited');
  const {proxy} = JSON.parse(config.value);
  failure = EXIT.runtime;
  const browser = await chromium.launch({
    ...(chrome ? {executablePath: chrome} : {}), headless:false, chromiumSandbox:true,
    ...(proxy ? {proxy:{server:proxy.replace('socks5h:', 'socks5:')}} : {})
  });
  try {
    const context = await browser.newContext();
    for (const source of sources) await signIn(context,source);
  } finally { await browser.close(); pipe.close(); }
}
run().catch(()=>{process.exitCode=failure;pipe.close();});
