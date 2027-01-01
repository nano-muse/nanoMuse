/**
 * The services Settings → Connectors offers: each one's remote MCP server and how
 * it lets a client in. Checked against the live endpoints on 2026-10-04 (a bare
 * `initialize` to each: a 401 with `resource_metadata` is the MCP authorization
 * flow, a 200 is an open server, a 401 without metadata wants a key). The
 * text is ours; the names and addresses are the vendors'. Shared by the host
 * (what to connect to) and the browser (what to show), so no React here.
 */

export type Category = 'work' | 'dev' | 'design' | 'money' | 'data' | 'infra' | 'search' | 'talk' | 'files' | 'misc'

export type CatalogueAuth =
  /**
   * The MCP authorization flow: discovery, dynamic client registration, PKCE. Some
   * services do not register clients by themselves (`clientIdRequired`): the person
   * creates an OAuth app in the vendor's developer settings (`developer`) with our
   * loopback redirect URI and pastes its client id (and secret, if it has one).
   * An entry can pin the scopes a sign-in asks for (`scopes`); without it, the
   * client asks for everything the server advertises.
   */
  | { kind: 'oauth'; clientIdRequired?: true; clientSecretRequired?: true; issuer?: string; developer?: string; scopes?: string[] }
  /** A key the person pastes; sent as a header or a query parameter. */
  | { kind: 'key'; header?: string; prefix?: string; query?: string; where: string }
  /** No credential at all. */
  | { kind: 'none' }
  /** Probe first: open if `initialize` answers, OAuth if it asks. */
  | { kind: 'auto' }

export interface CatalogueEntry {
  id: string
  name: string
  category: Category
  /** The Streamable HTTP endpoint. */
  url: string
  /** Only this exact previous catalogue address needs a new sign-in. */
  retiredUrl?: string
  auth: CatalogueAuth
  /** The vendor's page about the server, for the detail view. */
  docs: string
  /** One line, ours, in both languages. */
  about: { en: string; zh: string }
  /** A simple-icons slug when the client has the mark; a letter mark otherwise. */
  icon?: string
  /** Brand colour for the letter mark / icon tint, `#rrggbb`. */
  color: string
}

export const CATALOGUE: CatalogueEntry[] = [
  // ---- work: notes, tasks, projects
  { id: 'notion', name: 'Notion', category: 'work', url: 'https://mcp.notion.com/mcp', auth: { kind: 'oauth' }, docs: 'https://developers.notion.com/docs/mcp', icon: 'notion', color: '#000000',
    about: { en: 'Search, read and write your pages and databases.', zh: '搜索、阅读和编辑你的页面与数据库。' } },
  { id: 'linear', name: 'Linear', category: 'work', url: 'https://mcp.linear.app/mcp', auth: { kind: 'oauth' }, docs: 'https://linear.app/docs/mcp', icon: 'linear', color: '#5E6AD2',
    about: { en: 'Issues, projects and cycles: find, create and update them.', zh: '查找、创建和更新 issue、项目与周期。' } },
  { id: 'atlassian', name: 'Atlassian · Jira & Confluence', category: 'work', url: 'https://mcp.atlassian.com/v2/mcp', auth: { kind: 'oauth' }, docs: 'https://support.atlassian.com/rovo/docs/getting-started-with-the-atlassian-remote-mcp-server/', icon: 'atlassian', color: '#0052CC',
    about: { en: 'Jira issues and Confluence pages across your sites.', zh: '你各个站点里的 Jira 事项和 Confluence 页面。' } },
  { id: 'asana', name: 'Asana', category: 'work', url: 'https://mcp.asana.com/v2/mcp', retiredUrl: 'https://mcp.asana.com/mcp',
    auth: { kind: 'oauth', clientIdRequired: true, clientSecretRequired: true, issuer: 'https://app.asana.com', developer: 'https://app.asana.com/0/my-apps' },
    docs: 'https://developers.asana.com/docs/integrating-with-asanas-mcp-server', icon: 'asana', color: '#F06A6A',
    about: { en: 'Tasks, projects and goals. Requires the client ID and secret of your own Asana MCP app.', zh: '查看任务、项目与目标。需要你自己的 Asana MCP 应用的客户端 ID 和密钥。' } },
  { id: 'monday', name: 'monday.com', category: 'work', url: 'https://mcp.monday.com/mcp', auth: { kind: 'oauth' }, docs: 'https://developer.monday.com/apps/docs/mondaycom-mcp-integration', color: '#FF3D57',
    about: { en: 'Boards, items and updates.', zh: '看板、条目与更新。' } },
  { id: 'clickup', name: 'ClickUp', category: 'work', url: 'https://mcp.clickup.com/mcp', auth: { kind: 'oauth' }, docs: 'https://developer.clickup.com/', icon: 'clickup', color: '#7B68EE',
    about: { en: 'Tasks, lists, docs and comments.', zh: '任务、清单、文档与评论。' } },
  { id: 'todoist', name: 'Todoist', category: 'work', url: 'https://ai.todoist.net/mcp', auth: { kind: 'oauth' }, docs: 'https://developer.todoist.com/api/v1/#tag/MCP-Server', icon: 'todoist', color: '#E44332',
    about: { en: 'Your to-dos and projects.', zh: '你的待办与项目。' } },
  { id: 'airtable', name: 'Airtable', category: 'work', url: 'https://mcp.airtable.com/mcp', auth: { kind: 'oauth' }, docs: 'https://airtable.com/developers/web', icon: 'airtable', color: '#18BFFF',
    about: { en: 'Bases, tables and records.', zh: '数据库、表格与记录。' } },
  { id: 'hubspot', name: 'HubSpot', category: 'work', url: 'https://mcp.hubspot.com/', auth: { kind: 'oauth', clientIdRequired: true, developer: 'https://developers.hubspot.com/' }, docs: 'https://developers.hubspot.com/mcp', icon: 'hubspot', color: '#FF7A59',
    about: { en: 'Contacts, companies, deals and tickets in your CRM.', zh: 'CRM 里的联系人、公司、交易与工单。' } },
  { id: 'attio', name: 'Attio', category: 'work', url: 'https://mcp.attio.com/mcp', auth: { kind: 'oauth' }, docs: 'https://docs.attio.com/', color: '#1C1C1C',
    about: { en: 'People, companies, deals and notes in your Attio CRM.', zh: 'Attio CRM 里的人、公司、交易与笔记。' } },
  { id: 'close', name: 'Close', category: 'work', url: 'https://mcp.close.com/mcp', auth: { kind: 'oauth' }, docs: 'https://developer.close.com/mcp/', color: '#1463FF',
    about: { en: 'Leads, opportunities and activities in Close CRM.', zh: 'Close CRM 里的线索、商机与活动。' } },
  { id: 'intercom', name: 'Intercom', category: 'work', url: 'https://mcp.intercom.com/mcp', auth: { kind: 'auto' }, docs: 'https://developers.intercom.com/docs/guides/mcp', icon: 'intercom', color: '#6AFDEF',
    about: { en: 'Conversations, contacts and help-centre articles.', zh: '对话、联系人与帮助中心文章。' } },
  { id: 'fireflies', name: 'Fireflies.ai', category: 'work', url: 'https://api.fireflies.ai/mcp', auth: { kind: 'oauth' }, docs: 'https://docs.fireflies.ai/mcp', color: '#7A3FF2',
    about: { en: 'Meeting transcripts, summaries and action items.', zh: '会议转写、摘要与待办事项。' } },
  { id: 'calcom', name: 'Cal.com', category: 'work', url: 'https://mcp.cal.com/mcp', auth: { kind: 'oauth' }, docs: 'https://cal.com/help/mcp', icon: 'caldotcom', color: '#292929',
    about: { en: 'Bookings, availability and event types.', zh: '预约、空闲时段与活动类型。' } },
  { id: 'granola', name: 'Granola', category: 'work', url: 'https://mcp.granola.ai/mcp', auth: { kind: 'oauth' }, docs: 'https://www.granola.ai/mcp', color: '#4C6444',
    about: { en: 'Your meeting notes, transcripts and summaries from Granola.', zh: 'Granola 里的会议笔记、转写与摘要。' } },
  { id: 'otter', name: 'Otter', category: 'work', url: 'https://mcp.otter.ai/mcp', auth: { kind: 'oauth' }, docs: 'https://otter.ai/mcp', color: '#3944BC',
    about: { en: 'Meeting transcripts, summaries and action items from Otter.', zh: 'Otter 里的会议转写、摘要与待办事项。' } },
  { id: 'readwise', name: 'Readwise', category: 'work', url: 'https://mcp2.readwise.io/mcp', auth: { kind: 'oauth' }, docs: 'https://readwise.io/mcp', color: '#E8B33D',
    about: { en: 'Your highlights and Reader library: search, save and organise.', zh: '你的划线与 Reader 文库：搜索、保存和整理。' } },
  { id: 'beehiiv', name: 'Beehiiv', category: 'work', url: 'https://mcp.beehiiv.com/mcp', auth: { kind: 'oauth' }, docs: 'https://www.beehiiv.com/support/article/39255979546263-getting-started-with-the-beehiiv-mcp', color: '#000000',
    about: { en: 'Your newsletters, posts and subscribers.', zh: '你的通讯、文章与订阅者。' } },
  { id: 'klaviyo', name: 'Klaviyo', category: 'work', url: 'https://mcp.klaviyo.com/mcp', auth: { kind: 'oauth' }, docs: 'https://developers.klaviyo.com/en/docs/klaviyo_mcp_server', color: '#49CD8E',
    about: { en: 'Profiles, lists, campaigns and flows in your Klaviyo account.', zh: 'Klaviyo 账户里的用户、列表、营销活动与自动化流程。' } },
  { id: 'gohighlevel', name: 'GoHighLevel', category: 'work', url: 'https://services.leadconnectorhq.com/mcp', auth: { kind: 'oauth' }, docs: 'https://marketplace.gohighlevel.com/docs/integrations/mcp-server', color: '#155EEF',
    about: { en: 'Contacts, conversations, calendars and pipelines in HighLevel.', zh: 'HighLevel 里的联系人、对话、日历与销售管道。' } },
  { id: 'printify', name: 'Printify', category: 'work', url: 'https://mcp.printify.com/mcp', auth: { kind: 'oauth' }, docs: 'https://developers.printify.com/mcp', color: '#39B75D',
    about: { en: 'Your Printify shops, products and orders.', zh: '你的 Printify 店铺、商品与订单。' } },
  { id: 'lemlist', name: 'Lemlist', category: 'work', url: 'https://app.lemlist.com/mcp', auth: { kind: 'key', header: 'X-API-Key', where: 'Settings → Team → Integrations → API key' }, docs: 'https://developer.lemlist.com/mcp/setup', color: '#316BFF',
    about: { en: 'Campaigns, leads and activities in lemlist.', zh: 'lemlist 里的营销活动、潜在客户与动态。' } },

  // ---- talk
  { id: 'slack', name: 'Slack', category: 'talk', url: 'https://mcp.slack.com/mcp', auth: { kind: 'oauth', clientIdRequired: true, developer: 'https://api.slack.com/apps' }, docs: 'https://docs.slack.dev/ai/mcp-server/', color: '#4A154B',
    about: { en: 'Search and read channels and messages in your workspace.', zh: '搜索和阅读你工作区里的频道与消息。' } },
  { id: 'discord', name: 'Discord', category: 'talk', url: 'https://mcp.discord.com/mcp', auth: { kind: 'oauth', clientIdRequired: true, developer: 'https://discord.com/developers/applications' }, docs: 'https://discord.com/developers/docs/intro', icon: 'discord', color: '#5865F2',
    about: { en: 'Your servers and channels.', zh: '你的服务器与频道。' } },
  { id: 'gmail', name: 'Gmail', category: 'talk', url: 'https://gmailmcp.googleapis.com/mcp/v1', auth: { kind: 'oauth', clientIdRequired: true, developer: 'https://console.cloud.google.com/apis/credentials', scopes: ['https://www.googleapis.com/auth/gmail.readonly'] }, docs: 'https://developers.google.com/workspace/guides/configure-mcp-servers', color: '#EA4335',
    about: { en: 'Search and read mail in Gmail.', zh: '搜索和阅读 Gmail 里的邮件。' } },

  // ---- dev
  { id: 'github', name: 'GitHub', category: 'dev', url: 'https://api.githubcopilot.com/mcp/', auth: { kind: 'oauth', clientIdRequired: true, developer: 'https://github.com/settings/developers' }, docs: 'https://github.com/github/github-mcp-server', icon: 'github', color: '#181717',
    about: { en: 'Repositories, issues, pull requests and code search.', zh: '仓库、issue、PR 与代码搜索。' } },
  { id: 'gitlab', name: 'GitLab', category: 'dev', url: 'https://gitlab.com/api/v4/mcp', auth: { kind: 'oauth' }, docs: 'https://docs.gitlab.com/user/gitlab_duo/model_context_protocol/mcp_server/', color: '#FC6D26',
    about: { en: 'Projects, issues, merge requests and pipelines on gitlab.com.', zh: 'gitlab.com 上的项目、议题、合并请求与流水线。' } },
  { id: 'sentry', name: 'Sentry', category: 'dev', url: 'https://mcp.sentry.dev/mcp', auth: { kind: 'oauth' }, docs: 'https://docs.sentry.io/product/sentry-mcp/', icon: 'sentry', color: '#362D59',
    about: { en: 'Errors, issues and performance data from your projects.', zh: '你项目里的错误、问题与性能数据。' } },
  { id: 'logbrew', name: 'LogBrew', category: 'dev', url: 'https://logbrew.co/mcp', auth: { kind: 'oauth' }, docs: 'https://docs.logbrew.co/guides/mcp', color: '#3C2B24',
    about: { en: 'Errors, logs, traces and product analytics in one place.', zh: '错误、日志、链路追踪和产品分析，集中在一处查看。' } },
  { id: 'vercel', name: 'Vercel', category: 'dev', url: 'https://mcp.vercel.com', auth: { kind: 'oauth' }, docs: 'https://vercel.com/docs/mcp/vercel-mcp', icon: 'vercel', color: '#000000',
    about: { en: 'Projects, deployments and logs.', zh: '项目、部署与日志。' } },
  { id: 'netlify', name: 'Netlify', category: 'dev', url: 'https://netlify-mcp.netlify.app/mcp', auth: { kind: 'oauth' }, docs: 'https://docs.netlify.com/build/build-with-ai/netlify-mcp-server/', icon: 'netlify', color: '#00C7B7',
    about: { en: 'Sites, deploys and environment variables.', zh: '站点、部署与环境变量。' } },
  { id: 'railway', name: 'Railway', category: 'dev', url: 'https://mcp.railway.com/', auth: { kind: 'oauth' }, docs: 'https://docs.railway.com/reference/mcp-server', icon: 'railway', color: '#0B0D0E',
    about: { en: 'Projects, services and deployments.', zh: '项目、服务与部署。' } },
  { id: 'render', name: 'Render', category: 'dev', url: 'https://mcp.render.com/mcp', auth: { kind: 'oauth', clientIdRequired: true, developer: 'https://dashboard.render.com/' }, docs: 'https://render.com/docs/mcp-server', icon: 'render', color: '#46E3B7',
    about: { en: 'Services, deploys, logs and databases on Render.', zh: 'Render 上的服务、部署、日志与数据库。' } },
  { id: 'heroku', name: 'Heroku', category: 'dev', url: 'https://mcp.heroku.com/mcp', auth: { kind: 'key', header: 'Authorization', prefix: 'Bearer ', where: 'Account settings → API Key' }, docs: 'https://devcenter.heroku.com/articles/heroku-mcp-server', color: '#430098',
    about: { en: 'Apps, dynos, add-ons and logs.', zh: '应用、dyno、插件与日志。' } },
  { id: 'digitalocean', name: 'DigitalOcean', category: 'dev', url: 'https://mcp.digitalocean.com/mcp', auth: { kind: 'auto' }, docs: 'https://docs.digitalocean.com/reference/mcp/', icon: 'digitalocean', color: '#0080FF',
    about: { en: 'Droplets, apps and databases.', zh: 'Droplet、应用与数据库。' } },
  { id: 'buildkite', name: 'Buildkite', category: 'dev', url: 'https://mcp.buildkite.com/mcp', auth: { kind: 'oauth' }, docs: 'https://buildkite.com/docs/apis/mcp-server', icon: 'buildkite', color: '#14CC80',
    about: { en: 'Pipelines, builds and test results.', zh: '流水线、构建与测试结果。' } },
  { id: 'bitrise', name: 'Bitrise', category: 'dev', url: 'https://mcp.bitrise.io/mcp', auth: { kind: 'oauth', clientIdRequired: true, developer: 'https://app.bitrise.io/' }, docs: 'https://docs.bitrise.io/', icon: 'bitrise', color: '#683D87',
    about: { en: 'Apps, builds and artifacts.', zh: '应用、构建与产物。' } },
  { id: 'semgrep', name: 'Semgrep', category: 'dev', url: 'https://mcp.semgrep.ai/mcp', auth: { kind: 'oauth' }, docs: 'https://semgrep.dev/docs/mcp', color: '#2ACFA6',
    about: { en: 'Scan code for security findings.', zh: '扫描代码里的安全问题。' } },
  { id: 'postman', name: 'Postman', category: 'dev', url: 'https://mcp.postman.com/mcp', auth: { kind: 'oauth' }, docs: 'https://learning.postman.com/docs/postman-ai-agent-builder/mcp-requests/overview/', icon: 'postman', color: '#FF6C37',
    about: { en: 'Collections, environments and requests.', zh: '集合、环境与请求。' } },
  { id: 'jam', name: 'Jam', category: 'dev', url: 'https://mcp.jam.dev/mcp', auth: { kind: 'oauth' }, docs: 'https://jam.dev/docs/debug-a-jam/mcp', color: '#7C3AED',
    about: { en: 'Bug reports with their console, network and video.', zh: '带控制台、网络和录屏的 bug 报告。' } },
  { id: 'stytch', name: 'Stytch', category: 'dev', url: 'https://mcp.stytch.dev/mcp', auth: { kind: 'oauth' }, docs: 'https://stytch.com/docs/workspace-management/stytch-mcp', color: '#19303D',
    about: { en: 'Your Stytch projects and their settings.', zh: '你的 Stytch 项目与设置。' } },
  { id: 'honeycomb', name: 'Honeycomb', category: 'dev', url: 'https://mcp.honeycomb.io/mcp', auth: { kind: 'oauth' }, docs: 'https://docs.honeycomb.io/integrations/mcp/', color: '#F6A914',
    about: { en: 'Query your traces, metrics and triggers.', zh: '查询你的链路、指标与触发器。' } },
  { id: 'pagerduty', name: 'PagerDuty', category: 'dev', url: 'https://mcp.pagerduty.com/mcp', auth: { kind: 'oauth', clientIdRequired: true, developer: 'https://developer.pagerduty.com/' }, docs: 'https://developer.pagerduty.com/docs/mcp-server', icon: 'pagerduty', color: '#06AC38',
    about: { en: 'Incidents, services and who is on call.', zh: '事故、服务与当前值班。' } },
  { id: 'cf-bindings', name: 'Cloudflare Workers', category: 'dev', url: 'https://bindings.mcp.cloudflare.com/mcp', auth: { kind: 'oauth' }, docs: 'https://developers.cloudflare.com/agents/model-context-protocol/mcp-servers-for-cloudflare/', icon: 'cloudflare', color: '#F38020',
    about: { en: 'Workers, KV, R2 and D1 in your account.', zh: '你账户里的 Workers、KV、R2 与 D1。' } },
  { id: 'cf-observability', name: 'Cloudflare Observability', category: 'dev', url: 'https://observability.mcp.cloudflare.com/mcp', auth: { kind: 'oauth' }, docs: 'https://developers.cloudflare.com/agents/model-context-protocol/mcp-servers-for-cloudflare/', icon: 'cloudflare', color: '#F38020',
    about: { en: 'Logs and analytics of your Workers.', zh: '你的 Workers 的日志与分析。' } },
  { id: 'cf-radar', name: 'Cloudflare Radar', category: 'data', url: 'https://radar.mcp.cloudflare.com/mcp', auth: { kind: 'oauth' }, docs: 'https://developers.cloudflare.com/agents/model-context-protocol/mcp-servers-for-cloudflare/', icon: 'cloudflare', color: '#F38020',
    about: { en: 'Internet traffic trends, outages and URL scans.', zh: '互联网流量趋势、故障与 URL 扫描。' } },
  { id: 'cf-browser', name: 'Cloudflare Browser Rendering', category: 'dev', url: 'https://browser.mcp.cloudflare.com/mcp', auth: { kind: 'oauth' }, docs: 'https://developers.cloudflare.com/agents/model-context-protocol/mcp-servers-for-cloudflare/', icon: 'cloudflare', color: '#F38020',
    about: { en: 'Fetch pages, take screenshots, turn pages into Markdown.', zh: '抓取网页、截图、把页面转成 Markdown。' } },
  { id: 'cf-docs', name: 'Cloudflare Docs', category: 'dev', url: 'https://docs.mcp.cloudflare.com/mcp', auth: { kind: 'none' }, docs: 'https://developers.cloudflare.com/agents/model-context-protocol/mcp-servers-for-cloudflare/', icon: 'cloudflare', color: '#F38020',
    about: { en: "Cloudflare's documentation, searchable.", zh: 'Cloudflare 的文档，可搜索。' } },
  { id: 'mslearn', name: 'Microsoft Learn', category: 'dev', url: 'https://learn.microsoft.com/api/mcp', auth: { kind: 'none' }, docs: 'https://learn.microsoft.com/training/support/mcp', color: '#0078D4',
    about: { en: "Microsoft's documentation and code samples.", zh: '微软的文档与代码示例。' } },
  { id: 'deepwiki', name: 'DeepWiki', category: 'dev', url: 'https://mcp.deepwiki.com/mcp', auth: { kind: 'none' }, docs: 'https://docs.devin.ai/work-with-devin/deepwiki-mcp', color: '#1D4ED8',
    about: { en: 'Ask questions about any public GitHub repository.', zh: '就任何公开的 GitHub 仓库提问。' } },
  { id: 'context7', name: 'Context7', category: 'dev', url: 'https://mcp.context7.com/mcp', auth: { kind: 'auto' }, docs: 'https://context7.com/docs', color: '#111827',
    about: { en: 'Up-to-date documentation for libraries and frameworks.', zh: '各种库与框架的最新文档。' } },

  // ---- data: databases and platforms
  { id: 'supabase', name: 'Supabase', category: 'data', url: 'https://mcp.supabase.com/mcp', auth: { kind: 'oauth' }, docs: 'https://supabase.com/docs/guides/getting-started/mcp', icon: 'supabase', color: '#3FCF8E',
    about: { en: 'Projects, tables, SQL and edge functions.', zh: '项目、表、SQL 与边缘函数。' } },
  { id: 'neon', name: 'Neon', category: 'data', url: 'https://mcp.neon.tech/mcp', auth: { kind: 'oauth' }, docs: 'https://neon.com/docs/ai/neon-mcp-server', icon: 'neon', color: '#00E599',
    about: { en: 'Postgres projects, branches and queries.', zh: 'Postgres 项目、分支与查询。' } },
  { id: 'prisma', name: 'Prisma Postgres', category: 'data', url: 'https://mcp.prisma.io/mcp', auth: { kind: 'oauth' }, docs: 'https://www.prisma.io/docs/postgres/integrations/mcp-server', icon: 'prisma', color: '#2D3748',
    about: { en: 'Your Prisma Postgres databases.', zh: '你的 Prisma Postgres 数据库。' } },
  { id: 'algolia', name: 'Algolia', category: 'data', url: 'https://mcp.algolia.com/mcp', auth: { kind: 'oauth' }, docs: 'https://www.algolia.com/doc/', icon: 'algolia', color: '#003DFF',
    about: { en: 'Indices, records and search analytics.', zh: '索引、记录与搜索分析。' } },
  { id: 'octagon', name: 'Octagon', category: 'data', url: 'https://mcp.octagonagents.com/mcp', auth: { kind: 'oauth' }, docs: 'https://docs.octagonagents.com/guide/mcp-server.html', color: '#0F172A',
    about: { en: 'Financial filings, earnings and market research.', zh: '财报、公告与市场研究。' } },
  { id: 'audioscrape', name: 'Audioscrape', category: 'data', url: 'https://mcp.audioscrape.com', auth: { kind: 'oauth' }, docs: 'https://www.audioscrape.com/mcp', color: '#0EA5E9',
    about: { en: 'Search what was said in podcasts and public meetings.', zh: '搜索播客和公开会议里说过的话。' } },

  // ---- design
  { id: 'figma', name: 'Figma', category: 'design', url: 'https://mcp.figma.com/mcp', auth: { kind: 'oauth' }, docs: 'https://help.figma.com/hc/en-us/articles/32132100833559', icon: 'figma', color: '#F24E1E',
    about: { en: 'Design files, frames and their code context.', zh: '设计文件、画板与它们的代码上下文。' } },
  { id: 'miro', name: 'Miro', category: 'design', url: 'https://mcp.miro.com/mcp', auth: { kind: 'oauth' }, docs: 'https://developers.miro.com/docs/miro-mcp', color: '#FFD02F',
    about: { en: 'Your boards: read, add and arrange what is on them.', zh: '你的白板：读取、添加和整理上面的内容。' } },
  { id: 'canva', name: 'Canva', category: 'design', url: 'https://mcp.canva.com/mcp', auth: { kind: 'oauth' }, docs: 'https://www.canva.dev/docs/connect/canva-mcp-server-setup/', color: '#00C4CC',
    about: { en: 'Create, search and export designs.', zh: '创建、搜索和导出设计。' } },
  { id: 'levea', name: 'Levea', category: 'design', url: 'https://api.livecore.ai/api/v1/misc/mcp', auth: { kind: 'oauth' }, docs: 'https://github.com/brajendrak00068/agentic-ai-video-production/blob/main/mcp-server/README.md', color: '#7C3AED',
    about: { en: 'Edit videos, add captions and export MP4 files.', zh: '剪辑视频、添加字幕并导出 MP4 文件。' } },
  { id: 'webflow', name: 'Webflow', category: 'design', url: 'https://mcp.webflow.com/mcp', auth: { kind: 'oauth' }, docs: 'https://developers.webflow.com/data/docs/ai-tools', icon: 'webflow', color: '#146EF5',
    about: { en: 'Sites, pages and CMS collections.', zh: '站点、页面与 CMS 集合。' } },
  { id: 'wix', name: 'Wix', category: 'design', url: 'https://mcp.wix.com/mcp', auth: { kind: 'oauth' }, docs: 'https://www.wix.com/studio/developers/mcp-server', icon: 'wix', color: '#0C6EFC',
    about: { en: 'Your Wix sites and their business data.', zh: '你的 Wix 站点及其业务数据。' } },

  // ---- money
  { id: 'stripe', name: 'Stripe', category: 'money', url: 'https://mcp.stripe.com', auth: { kind: 'oauth' }, docs: 'https://docs.stripe.com/mcp', icon: 'stripe', color: '#635BFF',
    about: { en: 'Customers, payments, invoices and subscriptions.', zh: '客户、付款、账单与订阅。' } },
  { id: 'quickbooks', name: 'QuickBooks', category: 'money', url: 'https://mcp.quickbooks.intuit.com/mcp', auth: { kind: 'oauth' }, docs: 'https://developer.intuit.com/', color: '#2CA01C',
    about: { en: 'Invoices, customers, expenses and reports in your books.', zh: '账本里的发票、客户、支出与报表。' } },
  { id: 'ynab', name: 'YNAB', category: 'money', url: 'https://api.ynab.com/mcp', auth: { kind: 'oauth' }, docs: 'https://api.ynab.com/', color: '#3B5BDB',
    about: { en: 'Your budgets, accounts and transactions.', zh: '你的预算、账户与交易记录。' } },
  { id: 'paypal', name: 'PayPal', category: 'money', url: 'https://mcp.paypal.com/mcp', auth: { kind: 'oauth' }, docs: 'https://developer.paypal.com/tools/mcp-server/', icon: 'paypal', color: '#003087',
    about: { en: 'Invoices, orders, subscriptions and disputes.', zh: '账单、订单、订阅与争议。' } },
  { id: 'square', name: 'Square', category: 'money', url: 'https://mcp.squareup.com/mcp', auth: { kind: 'oauth' }, docs: 'https://developer.squareup.com/docs/mcp', icon: 'square', color: '#3E4348',
    about: { en: 'Payments, orders, catalog and customers.', zh: '收款、订单、商品目录与顾客。' } },
  { id: 'dodo', name: 'Dodo Payments', category: 'money', url: 'https://mcp.dodopayments.com/mcp', auth: { kind: 'oauth' }, docs: 'https://docs.dodopayments.com/developer-resources/mcp-server', color: '#FF6B35',
    about: { en: 'Products, payments and subscriptions.', zh: '商品、付款与订阅。' } },
  // Xero's consumer server publishes no registration endpoint (Xero Identity has
  // no dynamic registration), so this uses the developer endpoint with the
  // person's own Xero app, like the other bring-your-own-app entries. The scopes
  // start read-only: the read scope of each tool group in Xero's own table, plus
  // the sign-in scopes, so a connection can look but not change anything.
  { id: 'xero', name: 'Xero', category: 'money', url: 'https://api.xero.com/mcp/v1', auth: { kind: 'oauth', clientIdRequired: true, developer: 'https://developer.xero.com/', scopes: ['openid', 'profile', 'email', 'offline_access', 'accounting.invoices.read', 'accounting.contacts.read', 'accounting.banktransactions.read', 'accounting.payments.read', 'accounting.manualjournals.read', 'accounting.settings.read', 'accounting.reports.profitandloss.read', 'accounting.reports.balancesheet.read', 'accounting.reports.trialbalance.read', 'accounting.reports.aged.read'] }, docs: 'https://developer.xero.com/documentation/guides/remote-mcp/overview', color: '#13B5EA',
    about: { en: 'Invoices, contacts, payments and reports in your Xero organisations.', zh: 'Xero 组织里的发票、联系人、付款与报表。' } },
  // ---- files
  { id: 'dropbox', name: 'Dropbox', category: 'files', url: 'https://mcp.dropbox.com/mcp', auth: { kind: 'oauth' }, docs: 'https://www.dropbox.com/developers', icon: 'dropbox', color: '#0061FF',
    about: { en: 'Search and read the files in your Dropbox.', zh: '搜索和阅读 Dropbox 里的文件。' } },
  { id: 'box', name: 'Box', category: 'files', url: 'https://mcp.box.com', auth: { kind: 'oauth', clientIdRequired: true, developer: 'https://app.box.com/developers/console' }, docs: 'https://developer.box.com/guides/box-mcp/remote/', icon: 'box', color: '#0061D5',
    about: { en: 'Files, folders and their contents in Box.', zh: 'Box 里的文件、文件夹与内容。' } },
  { id: 'egnyte', name: 'Egnyte', category: 'files', url: 'https://mcp-server.egnyte.com/mcp', auth: { kind: 'oauth' }, docs: 'https://developers.egnyte.com/docs/mcp', color: '#00A0DF',
    about: { en: 'Search, read and upload in your Egnyte.', zh: '在 Egnyte 里搜索、阅读和上传。' } },

  // ---- search and the web
  { id: 'exa', name: 'Exa', category: 'search', url: 'https://mcp.exa.ai/mcp', auth: { kind: 'none' }, docs: 'https://docs.exa.ai/reference/exa-mcp', color: '#1F2937',
    about: { en: 'Web search and page contents built for agents.', zh: '面向智能体的网页搜索与正文抓取。' } },
  { id: 'tavily', name: 'Tavily', category: 'search', url: 'https://mcp.tavily.com/mcp/', auth: { kind: 'oauth' }, docs: 'https://docs.tavily.com/documentation/mcp', color: '#0F766E',
    about: { en: 'Search, extract and crawl the web.', zh: '搜索、提取与爬取网页。' } },
  { id: 'firecrawl', name: 'Firecrawl', category: 'search', url: 'https://mcp.firecrawl.dev/mcp', auth: { kind: 'none' }, docs: 'https://docs.firecrawl.dev/mcp-server', color: '#FF6A00',
    about: { en: 'Scrape and crawl sites into clean text.', zh: '把网站抓取、爬取成干净的文本。' } },
  { id: 'apify', name: 'Apify', category: 'search', url: 'https://mcp.apify.com/', auth: { kind: 'key', header: 'Authorization', prefix: 'Bearer ', where: 'Console → Settings → API & Integrations' }, docs: 'https://docs.apify.com/platform/integrations/mcp', color: '#FF9012',
    about: { en: 'Thousands of scrapers and automations as tools.', zh: '上千个抓取器与自动化，作为工具使用。' } },
  { id: 'simplescraper', name: 'Simplescraper', category: 'search', url: 'https://mcp.simplescraper.io/mcp', auth: { kind: 'oauth' }, docs: 'https://simplescraper.io/docs/mcp', color: '#2563EB',
    about: { en: 'Scrape pages and run your saved recipes.', zh: '抓取页面并运行你保存的抓取方案。' } },
  { id: 'globalping', name: 'Globalping', category: 'search', url: 'https://mcp.globalping.dev/mcp', auth: { kind: 'oauth' }, docs: 'https://github.com/jsdelivr/globalping-mcp-server', color: '#17D4A7',
    about: { en: 'Ping, traceroute and DNS from probes around the world.', zh: '从世界各地的探针发起 ping、traceroute 与 DNS 查询。' } },
  { id: 'huggingface', name: 'Hugging Face', category: 'search', url: 'https://huggingface.co/mcp', auth: { kind: 'none' }, docs: 'https://huggingface.co/settings/mcp', icon: 'huggingface', color: '#FFD21E',
    about: { en: 'Models, datasets, papers and Spaces on the Hub.', zh: 'Hub 上的模型、数据集、论文与 Spaces。' } },
  { id: 'amap', name: '高德地图 Amap', category: 'search', url: 'https://mcp.amap.com/mcp', auth: { kind: 'key', query: 'key', where: 'console.amap.com → 应用管理 → Web服务 Key' }, docs: 'https://lbs.amap.com/api/mcp-server/summary', color: '#1E88E5',
    about: { en: 'Places, routes, geocoding and weather in China.', zh: '地点、路线、地理编码与天气。' } },
  { id: 'zhipu-search', name: '智谱 Web Search', category: 'search', url: 'https://open.bigmodel.cn/api/mcp/web_search/mcp', auth: { kind: 'key', header: 'Authorization', prefix: 'Bearer ', where: 'open.bigmodel.cn → API Keys' }, docs: 'https://docs.bigmodel.cn/cn/guide/tools/web-search', color: '#3859FF',
    about: { en: "Web search through Zhipu's search tool.", zh: '通过智谱的搜索工具搜索网页。' } },
  // Runs of tools, chat, images and embeddings are billed to the person's AI/ML API account; finding
  // tools and models and checking the balance are free.
  { id: 'aimlapi', name: 'AI/ML API', category: 'search', url: 'https://mcp.aimlapi.com/mcp', auth: { kind: 'oauth' }, docs: 'https://docs.aimlapi.com/quickstart/mcp', color: '#0B0B0F',
    about: { en: 'Web search, pages as Markdown, documents, social data and AI models; runs are billed to your AI/ML API account.', zh: '网页搜索、网页转 Markdown、文档解析、社交平台数据和 AI 模型；运行按次计入你的 AI/ML API 账户。' } },

  // ---- misc
  { id: 'telnyx', name: 'Telnyx', category: 'talk', url: 'https://api.telnyx.com/v2/mcp', auth: { kind: 'key', header: 'Authorization', prefix: 'Bearer ', where: 'Mission Control → API Keys' }, docs: 'https://developers.telnyx.com/development/mcp', color: '#00C08B',
    about: { en: 'Numbers, messaging and calls on Telnyx.', zh: 'Telnyx 上的号码、短信与通话。' } },
  { id: 'turkish-airlines', name: 'Turkish Airlines', category: 'misc', url: 'https://mcp.turkishtechlab.com/mcp', auth: { kind: 'oauth' }, docs: 'https://mcp.turkishtechlab.com/', icon: 'turkishairlines', color: '#C70A0C',
    about: { en: 'Flights, bookings and Miles&Smiles.', zh: '航班、订票与 Miles&Smiles。' } },
  { id: 'oura', name: 'Oura', category: 'misc', url: 'https://api.ouraring.com/v2/mcp', auth: { kind: 'oauth' }, docs: 'https://cloud.ouraring.com/docs/', color: '#2D2D2D',
    about: { en: 'Your sleep, readiness and activity from the ring.', zh: '来自戒指的睡眠、恢复与活动数据。' } },
  { id: 'mercadopago', name: 'Mercado Pago', category: 'money', url: 'https://mcp.mercadopago.com/mcp', auth: { kind: 'key', header: 'Authorization', prefix: 'Bearer ', where: 'Your Developers panel → Credentials → Access token' }, docs: 'https://www.mercadopago.com/developers/en/docs/mcp-server', icon: 'mercadopago', color: '#009EE3',
    about: { en: 'Payments and the developer documentation.', zh: '收款与开发者文档。' } },
  { id: 'mercadolibre', name: 'Mercado Libre', category: 'money', url: 'https://mcp.mercadolibre.com/mcp', auth: { kind: 'key', header: 'Authorization', prefix: 'Bearer ', where: 'Developers panel → Access token' }, docs: 'https://developers.mercadolibre.com/en_us/mcp-server', color: '#FFE600',
    about: { en: 'Listings, orders and the developer documentation.', zh: '商品、订单与开发者文档。' } },
]

export const CATEGORY_ORDER: Category[] = ['work', 'talk', 'files', 'dev', 'data', 'design', 'money', 'search', 'misc']

export function catalogueEntry(id: string, savedUrl?: string): CatalogueEntry | undefined {
  const entry = CATALOGUE.find((e) => e.id === id)
  // A user-edited endpoint is not a target for the replacement service's credentials.
  if (entry?.retiredUrl && savedUrl !== undefined && savedUrl !== entry.retiredUrl && savedUrl !== entry.url) return undefined
  return entry
}
