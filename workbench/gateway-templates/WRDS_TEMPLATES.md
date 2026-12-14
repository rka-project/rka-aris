# 网关 WRDS 导出模板规格（提案）

用途：在 personal-gateway 上新增 `wrds_export` 模板，让工作台的智能体能做研究所需的取数，同时守住现有规则：每个模板是一条固定的参数化只读查询；智能体只能选模板、填参数；导出文件落在 PI 的 Mac 上（`~/WRDS-Exports`），由脚本读取，数据行不进入任何模型。

模板在网关管理端的 Review templates 里启用。这里给出每个模板的 ID、参数和校验、SQL、输出列，供你添加。SQL 用 `%(name)s` 命名参数（psycopg 风格），列表参数用 `= ANY(%(name)s)`。

## 核对方法

所有表和字段都在 2026-12-12 用现有的（2026-12-13 WRDS 重新连接后又完整核对了一遍，结果一致，并补充了下面标注的几处） `tables` 和 `columns` 模板，在 PI 的 WRDS 账号里核对过。核对脚本是 `probe.py`，候选清单在 `probe_spec.json`、`probe_spec2.json` 和 `probe_spec3.json`。脚本只输出某个名字存在与否，不打印导出内容。要重新核对，在工作台里运行：

```bash
COPYFILE_DISABLE=1 tar --no-xattrs -C gateway-templates -cf - probe.py probe_spec.json | bin/workbench run bash -lc 'mkdir -p /tmp/p && tar -x -C /tmp/p 2>/dev/null; python3 /tmp/p/probe.py /tmp/p/probe_spec.json'
```

| 表 | 结果 |
|---|---|
| `comp.funda` | 下列字段全部存在；`rouant`、`llcl`、`lllt` 不存在 |
| `comp.fundq` | 模板用到的字段全部存在；`xrentq`、`rouantq`、`llclq`、`llltq` 不存在（模板没有用它们） |
| `comp.company`、`comp.adsprate` | 全部存在 |
| `crsp.dsf_v2`、`crsp.dsi`、`crsp.ccmxpf_lnkhist` | 全部存在 |
| `wrdssec.wciklink_gvkey` | 25 列全部读到（PI 2026-12-13 同意打印元数据列名）。有效期列是 `link_start_date`、`link_end_date`，另有 `sec_start_date`、`sec_end_date`、`link_desc`、`sec_company_name`、`link_company_name` 和各类申报的计数列（`n10k`、`n10q`、`n8k` 等） |
| `wrdssec.wrds_forms` | 模板用到的 9 个字段全部存在，另有 `fsize`、`doccount`、`secpdate` 也存在（2026-12-13 用 `probe_spec3.json` 核对；`wrdssec_all` 不在本账号的 schema 列表里） |
| `ciq.wrds_erating`、`ciq.wrds_gvkey` | 全部存在 |

## 所有模板共用的约束

- 网关用只读数据库角色执行，设置 `statement_timeout`（建议 120 秒）。
- 标识符先用正则校验，再作为参数传入，不拼接字符串：
  - gvkey：`^\d{6}$`
  - permno：`^\d{5,6}$`
  - cik：`^\d{1,10}$`。`wrdssec` 各表里 CIK 是否补零存储，我没法在不读数据的情况下核实；上线前在网关端确认，再决定补齐到 10 位还是去掉前导零。
- 列表参数 1 到 50 个元素。日期用 `YYYY-MM-DD`，`start <= end`。
- 网关对每次导出的限制是最多 10,000 行、1 MiB，一次只跑一个导出（Gateway Tools 1.3.1 指南）。下面每个模板的参数范围都按这个限制设计，结果放得下。
- 超出限制就返回错误，不截断，避免智能体拿到残缺数据却以为是全量。智能体遇到这个错误时，应该把请求拆小再分次导出。
- 回执保持现有格式：`query`、`rows`、`bytes`、`sha256`、`filename`。

## 模板

### 1. `compustat_annual_panel`：多家公司的年度财务

取代或补充现有的单家公司模板 `compustat_annual`。这个模板用于把申报文件里的租赁承诺、债务，和数据库里的口径对上。

- 参数：
  - `gvkeys`：列表，1–50 个。
  - `start_year`、`end_year`：整数，跨度不超过 30 年。
- 最多约 1,500 行（50 家 × 30 年）。每行约 40 列，在 1 MiB 以内。

```sql
SELECT gvkey, datadate, fyear, fyr, conm, tic, cik, curcd,
       at, lt, sale, revt, ni, ib, oiadp, dltt, dlc, ceq, che,
       capx, ppent, ppegt, xint, xrd, xsga, emp,
       xrent, mrc1, mrc2, mrc3, mrc4, mrc5, mrct, mrcta,
       dd1, dd2, dd3, dd4, dd5
FROM comp.funda
WHERE gvkey = ANY(%(gvkeys)s)
  AND fyear BETWEEN %(start_year)s AND %(end_year)s
  AND indfmt = 'INDL' AND datafmt = 'STD' AND popsrc = 'D' AND consol = 'C'
ORDER BY gvkey, datadate;
```

各字段的含义：
- `xrent`：租金费用。
- `mrc1`–`mrc5`、`mrct`、`mrcta`：未来最低租金承诺，按年份分列，加合计。
- `dd1`–`dd5`：一年至五年内到期的长期债务。

`comp.funda` 里另有 `lol2`、`lse`、`dclo`、`txdb` 等字段。其中 `lol2` 可能和 ASC 842 之后的经营租赁负债有关，但我没核实它的定义，所以没放进模板。先查 Compustat 数据手册确认后再加。

### 2. `compustat_quarterly_panel`：多家公司的季度财务

季报更贴近每个园区交易的时点，也带公告日 `rdq`。

- 参数：
  - `gvkeys`：列表，1–25 个。
  - `start_year`、`end_year`：整数，跨度不超过 15 年。
- 最多约 1,500 行（25 家 × 15 年 × 4 季）。

```sql
SELECT gvkey, datadate, fyearq, fqtr, fyr, rdq, conm,
       atq, ltq, saleq, revtq, niq, oiadpq, dlttq, dlcq, ceqq, cheq,
       ppentq, capxy, xrdq, xsgaq, lltq
FROM comp.fundq
WHERE gvkey = ANY(%(gvkeys)s)
  AND fyearq BETWEEN %(start_year)s AND %(end_year)s
  AND indfmt = 'INDL' AND datafmt = 'STD' AND popsrc = 'D' AND consol = 'C'
ORDER BY gvkey, datadate;
```

### 3. `compustat_company`：公司基本信息

- 参数：`gvkeys`，列表，1–50 个。
- 最多 50 行。

```sql
SELECT gvkey, conm, cik, sic, naics, fic, loc
FROM comp.company
WHERE gvkey = ANY(%(gvkeys)s)
ORDER BY gvkey;
```

### 4. `cik_gvkey_link`：用 CIK 查 gvkey

样本里的公司是从 SEC 申报出发的，手上有的是 CIK。这个模板把 CIK 换成 gvkey，接上模板 1–3。

- 参数：`ciks`，列表，1–50 个。
- 最多几百行。

```sql
SELECT cik, gvkey, source, link_desc, link_start_date, link_end_date,
       sec_start_date, sec_end_date, sec_company_name, link_company_name, n10k, n10q
FROM wrdssec.wciklink_gvkey
WHERE cik = ANY(%(ciks)s)
ORDER BY cik, link_start_date, gvkey;
```

有效期列已核实（2026-12-13）：`link_start_date` 和 `link_end_date` 是链接的有效区间，`sec_start_date` 和 `sec_end_date` 是该 CIK 在 SEC 的申报区间。一个 CIK 对多个 gvkey 时，按申报日落在哪个 `link_*` 区间来选。`n10k`、`n10q` 是该链接下的申报份数，可用来判断哪条链接是主要的。

### 5. `ccm_link`：用 gvkey 查 CRSP 的 permno

- 参数：`gvkeys`，列表，1–50 个。
- 最多几百行。

```sql
SELECT gvkey, lpermno, lpermco, linktype, linkprim, linkdt, linkenddt
FROM crsp.ccmxpf_lnkhist
WHERE gvkey = ANY(%(gvkeys)s)
  AND linktype IN ('LU', 'LC')
  AND linkprim IN ('P', 'C')
ORDER BY gvkey, linkdt;
```

### 6. `crsp_daily_returns`：个股日收益

用于事件研究：看园区交易公告或申报披露前后的股价反应。

- 参数：
  - `permnos`：列表，1–5 个。
  - `start_date`、`end_date`：跨度不超过 1,100 天。
- 最多约 3,800 行（5 只股票 × 约 760 个交易日）。事件窗口一般远短于此，更长的区间分次导出。

```sql
SELECT permno, permco, dlycaldt, dlyret, dlyretx, dlyprc, dlycap, dlyvol, shrout
FROM crsp.dsf_v2
WHERE permno = ANY(%(permnos)s)
  AND dlycaldt BETWEEN %(start_date)s AND %(end_date)s
ORDER BY permno, dlycaldt;
```

`dsf_v2` 是新格式（CIZ）的表。它的月收益由日收益复利得到，和旧格式不完全一样。用日收益不受影响。

### 7. `crsp_market_daily`：市场指数日收益

事件研究的基准。

- 参数：`start_date`、`end_date`，跨度不超过 3,700 天。
- 最多约 2,550 行。

```sql
SELECT date, vwretd, ewretd, sprtrn
FROM crsp.dsi
WHERE date BETWEEN %(start_date)s AND %(end_date)s
ORDER BY date;
```

需要注意：`crsp.dsi` 是旧格式（SIZ）的表，旧格式在 2024 年 12 月之后停止更新。上线前请在网关端查一下 `max(date)`。如果停在 2024 年，要换成新格式的指数表。我没有核实新格式指数表的名字。

### 8. `sec_filings_index`：SEC 申报索引

列出样本公司的申报，补齐申报样本，并确定每份 10-K 和 10-Q 的提交日。

- 参数：
  - `ciks`：列表，1–10 个。
  - `forms`：可选，从固定清单里选：`10-K`、`10-K/A`、`10-Q`、`10-Q/A`、`8-K`、`8-K/A`、`S-1`、`S-3`、`424B2`、`DEF 14A`。
  - `start_date`、`end_date`。
- 行数上限 5,000。每行含文件路径，约 200 字节，5,000 行约 1 MiB。

```sql
SELECT DISTINCT cik, fdate, form, accession, coname, fname, wrdsfname, secadate, rdate
FROM wrdssec.wrds_forms
WHERE cik = ANY(%(ciks)s)
  AND fdate BETWEEN %(start_date)s AND %(end_date)s
  AND (%(forms)s::text[] IS NULL OR form = ANY(%(forms)s::text[]))
ORDER BY cik, fdate, accession;
```

同一份申报会按每个头部 CIK 各出一行（申报人、标的公司等），所以这里用 `DISTINCT`。计数时数 `accession`，不要数行。

### 9. `sp_ratings_legacy`：标普长期评级（旧表）

- 参数：
  - `gvkeys`：列表，1–20 个。
  - `start_date`、`end_date`：跨度不超过 20 年。
- 最多约 4,800 行（月度数据）。

```sql
SELECT gvkey, datadate, splticrm, spsdrm, spsticrm
FROM comp.adsprate
WHERE gvkey = ANY(%(gvkeys)s)
  AND datadate BETWEEN %(start_date)s AND %(end_date)s
ORDER BY gvkey, datadate;
```

这张表据我所知在 2017 年前后停止更新（推断）。近年的评级用模板 10。

### 10. `ciq_ratings`：Capital IQ 主体评级

- 参数：
  - `gvkeys`：列表，1–20 个。
  - `start_date`、`end_date`。
- 行数上限 5,000。

```sql
SELECT g.gvkey, r.company_id, r.entity_pname, r.ratingdate, r.ratingtime,
       r.ratingtypecode, r.ratingtypename, r.currentratingsymbol,
       r.outlook, r.creditwatch, r.unsol
FROM ciq.wrds_gvkey g
JOIN ciq.wrds_erating r ON r.company_id = g.companyid
WHERE g.gvkey = ANY(%(gvkeys)s)
  AND r.ratingdate BETWEEN %(start_date)s AND %(end_date)s
  AND r.ratingdate >= COALESCE(g.startdate, r.ratingdate)
  AND r.ratingdate <= COALESCE(g.enddate, r.ratingdate)
ORDER BY g.gvkey, r.ratingdate, r.ratingtime;
```

## 这些模板在本项目里怎么用

| 研究问题 | 模板 |
|---|---|
| 申报样本里的公司对应哪些 gvkey 和 permno | 4 → 5 |
| 申报文件里的租赁承诺和担保，和 Compustat 的口径是否一致 | 1、2 |
| 申报披露或园区公告前后的股价反应 | 6、7 |
| 申报样本是否完整，每份申报的提交日 | 8 |
| 担保和表外承诺与信用评级的关系 | 9、10 |

## 暂不提议的数据

- **TRACE 债券交易**：`trace`、`trace_enhanced` 可访问，但这篇论文目前不需要债券利差。需要时再单独写模板。
- **Audit Analytics**：`audit` 可访问。如果以后要看审计师对租赁或担保的意见，可以再加。
- **任意 SQL**：不建议开放。固定模板是这套规则能成立的前提。

## 附：Compustat 里的租赁字段（2026-12-13 查列名）

`comp.funda`（949 列）和 `comp.fundq`（648 列）里没有找到新租赁准则下的使用权资产和租赁负债字段：按名字模式（`rou`、`leas`、`ll*`、`lol*`、`ol*` 等）筛出来的只有旧口径的经营租赁最低付款额（`mrc1`–`mrc5`、`mrct`、`mrcta`）、租金费用（`xrent`、`irent`）、融资租赁义务（`dclo`、`clo`、`cld2`–`cld5`），以及 `lol2`、`lse`；`ll*` 开头的几列是银行业的贷款损失项目，不是租赁。季度表里只有 `lltq`、`lol2q`、`lseq`。

`comp_na_daily_all` 也查了（2026-12-13，`probe_spec4.json`）：它的 `funda` 同样是 949 列，筛出的字段与 `comp.funda` 相同，多出来的 `lco*` 是其他流动负债，不是租赁；`fundq`、`co_afnd1`、`co_afnd2` 里也没有。六个 schema 的表清单里没有名字带 lease、rou 或 842 的表（命中的只是 group、release 这类子串）。

所以：这个账号的 Compustat 取不到使用权资产和租赁负债。租赁口径的分析只能用旧的最低付款额字段，或者继续用我们自己从申报文件里取的数。Capital IQ（`ciq`，本账号可访问）的财务数据项里可能有，没有查。
