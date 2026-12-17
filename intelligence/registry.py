"""Governed code-owned definitions. Bump version when formula/source changes."""
from dataclasses import dataclass, asdict
import hashlib
import json

def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)

def sha(value):
    return hashlib.sha256(canonical(value).encode("ascii")).hexdigest()

@dataclass(frozen=True)
class Definition:
    code: str
    label: str
    department: str
    unit: str
    formula: str
    date_basis: str
    inclusion: str
    source: str
    scopes: tuple
    freshness_minutes: int
    sensitivity: str = "operational"
    status: str = "available"
    version: int = 1

    def data(self):
        # Convert tuples to JSON lists for stable database comparisons.
        return json.loads(canonical(asdict(self)))

    @property
    def digest(self):
        return sha(self.data())

SALES = ("tenant", "entity", "territory", "distributor", "outlet")
BEAT = ("tenant", "territory", "distributor", "outlet")
STORE = ("tenant", "entity", "campaign", "territory", "distributor", "outlet")
FIN = ("entity",)
HR = ("entity",)
MFG = ("entity", "warehouse")
SUPPORT = ("tenant",)
MKT = ("entity", "campaign")
D = Definition
ITEMS = [
    D("reviewed_order_value","Reviewed or confirmed order value","Sales","PKR","Sum of reviewed or confirmed order totals","Order creation date (PKT)","Reviewed and confirmed orders; line totals must reconcile; order activity only","sales.Order + sales.Line",SALES,60,"commercial",version=2),
    D("reviewed_orders","Reviewed or confirmed orders","Sales","orders","Count of reviewed or confirmed orders","Order creation date (PKT)","Reviewed and confirmed orders with valid matching lines","sales.Order + sales.Line",SALES,60,version=2),
    D("reviewed_units","Reviewed or confirmed order units","Sales","units","Sum of ordered base units","Order creation date (PKT)","Reviewed and confirmed orders; mixed SKU base units","sales.Order + sales.Line",SALES,60,version=2),
    D("planned_calls","Planned calls","Sales","calls","Count of assigned beat records","Beat day","All scoped beat records","sales.Beat",BEAT,60),
    D("visit_completion","Beat visit completion","Sales","%","Recorded visits / planned beat records × 100","Beat day","One recorded visit per assigned beat; not strike rate","sales.Beat + sales.Visit",BEAT,60),
    D("journal_count","Posted journals","Finance","journals","Count of posted journals","Intent accounting date","Posted journals, including reversals","finance.Journal",FIN,60,"financial"),
    D("gl_income_net","Net posted GL income","Finance","PKR","Income credits minus debits","Intent accounting date","All income accounts, including reversals; not net sales","finance.Line + finance.Journal + finance.Account",FIN,60,"financial"),
    D("gl_expense_net","Net posted GL expense","Finance","PKR","Expense debits minus credits","Intent accounting date","All expense accounts, including reversals; not COGS","finance.Line + finance.Journal + finance.Account",FIN,60,"financial"),
    D("gl_balance_gap","GL debit-credit gap","Finance","PKR","Sum of absolute journal-level debit minus credit differences","Intent accounting date","Posted journals and all valid scoped lines; no offsetting mismatches","finance.Line + finance.Journal",FIN,60,"financial"),
    D("recorded_presence","Recorded attendance presence","HR","%","Present attendance records / all recorded attendance × 100","Attendance day","No roster assumption; suppress fewer than five distinct employees","hr.Attendance + hr.Employee",HR,1440,"personal_aggregate"),
    D("released_output_units","Released production units","Manufacturing","units","Sum Run.quantity","Quality release business date","Released runs with matching batch and receipt/release movements","manufacturing.Run + inventory.Batch + inventory.StockMovement",MFG,60,version=2),
    D("osa","On-shelf availability","Trade Marketing","%","Sum available / sum listed × 100","Store audit approval timestamp (PKT)","Approved store audits; weighted by listed count, not unique stores","marketing.Record + masterdata.Outlet",STORE,60),
    D("oos","Out-of-stock rate","Trade Marketing","%","Sum (listed minus available) / sum listed × 100","Store audit approval timestamp (PKT)","Approved store audits","marketing.Record + masterdata.Outlet",STORE,60),
    D("sos","Share of shelf","Trade Marketing","%","Sum brand facings / sum total facings × 100","Store audit approval timestamp (PKT)","Approved store audits with valid counts","marketing.Record + masterdata.Outlet",STORE,60),
    D("perfect_store","Perfect Store checklist score","Trade Marketing","%","Sum passed / sum checks × 100","Store audit approval timestamp (PKT)","Approved audit checklist observations; not perfect-store outlet rate","marketing.Record + masterdata.Outlet",STORE,60),
    D("artwork_approvals","Artwork approvals","Marketing","records","Count of approved artwork versions","Record approval timestamp (PKT)","Approved artwork versions, not unique projects","marketing.Record + marketing.Campaign",MKT,60),
    D("posted_claim_accrual","Posted promotion claim accrual","Marketing","PKR","Sum of claim amount for posted intents","Intent accounting date","Posted claim accruals, not paid claims; reversal excluded by baseline guard","marketing.Claim → finance.OpenItem → finance.Intent → finance.Journal",MKT,60,"commercial",version=2),
    D("promo_roi","Verified campaign ROI","Marketing","%","(Actual gross profit − approved baseline profit) / posted promotion investment × 100","Campaign-to-date through the day before window end (PKT)","Phase 8 verified AR and posted dispatch COGS; unverified sales excluded","marketing.sales_roi.campaign_summary",("campaign",),60,"financial",version=2),
    D("otif","Warehouse on-time in-full delivery","Supply Chain","%","Qualifying shipments with every included line on time and zero refusal / shipments with a promise and proof × 100","Proof-of-delivery recorded date (PKT)","Count each shipment once; same eligibility as Phase 5 Warehouse","warehouse.DeliveryLine + warehouse.Packing",FIN,60,version=2),
    D("stock_accuracy","Warehouse inventory accuracy","Supply Chain","%","Exact posted count sessions / posted count sessions × 100","Opening operation date (PKT)","One count session per observation; same rounding as Phase 5 Warehouse","warehouse.CountSession + warehouse.Operation",FIN,60,version=2),
    D("tickets_opened","Support tickets opened","IT Support","tickets","Count of tickets opened","Ticket opened date (PKT)","All tickets opened in selected period","supportdesk.Ticket",SUPPORT,15),
    D("response_sla","Response SLA attainment","IT Support","%","Met response deadlines / (met + breached) × 100","Ticket opened date (PKT)","Pending on-time tickets excluded; evaluation at computation timestamp","supportdesk.Ticket",SUPPORT,15),
    D("resolution_sla","Resolution SLA attainment","IT Support","%","Met resolution deadlines / (met + breached) × 100","Ticket opened date (PKT)","Pending on-time tickets excluded; evaluation at computation timestamp","supportdesk.Ticket",SUPPORT,15),
    D("mean_resolution_minutes","Mean resolution elapsed time","IT Support","minutes","Sum elapsed resolution minutes / resolved tickets","Ticket opened date (PKT)","Resolved tickets only; elapsed time, not business time","supportdesk.Ticket",SUPPORT,15),
    D("sync_failures","Reported sync failures","IT Support","events","Count of reported sync failures","Failure reported date (PKT)","Distinct accepted failure events, not failed device count","supportdesk.Failure",SUPPORT,15),
]
# A governed definition exists even when an authoritative source or approved
# convention does not. Pending metrics cannot be refreshed or answered as facts.
PENDING = [
    ("net_sales","Net invoiced sales","Sales","PKR","Posted sales net of approved discounts/returns","Invoice posting + revenue reconciliation"),
    ("sales_mtd","MTD net sales","Sales","PKR","Net invoiced sales from month start","Invoice posting + revenue reconciliation"),
    ("sales_ytd","YTD net sales","Sales","PKR","Net invoiced sales from fiscal year start","Approved fiscal year + sales invoices"),
    ("sales_achievement","Sales target achievement","Sales","%","Net sales / approved net target × 100","Sales invoices + approved targets"),
    ("sales_growth","Net sales growth","Sales","%","(Current minus prior net sales) / prior × 100","Comparable invoiced periods"),
    ("strike_rate","Strike rate","Sales","%","Productive calls / all completed calls × 100","Order-to-visit link, approved productivity rule"),
    ("drop_size","Drop size","Sales","cases/call","Sales cases / productive calls","Order-to-visit link and base-to-carton conversion"),
    ("nd","Numeric distribution","Trade Marketing","%","Stocking outlets / defined relevant universe × 100","Versioned assortment and outlet universe"),
    ("wd","Weighted distribution","Trade Marketing","%","Category sales in stocked outlets / universe category sales × 100","Outlet category sales + assortment"),
    ("gross_margin","Gross margin","Finance","%","(Net revenue minus COGS) / net revenue × 100","Approved revenue and COGS account map"),
    ("dso","Days sales outstanding","Finance","days","Average AR / credit sales × days","Historical AR balances and credit invoice reconciliation"),
    ("dpo","Days payable outstanding","Finance","days","Average AP / credit purchases × days","Historical AP balances and credit purchase reconciliation"),
    ("ccc","Cash conversion cycle","Finance","days","DIO + DSO - DPO","Approved DIO/DSO/DPO basis"),
    ("inventory_turns","Inventory turns","Supply Chain","times","COGS / average inventory valuation","Historical valuation + approved COGS map"),
    ("stock_cover","Stock cover","Supply Chain","days","Available stock / average daily consumption","Time-stamped stock ledger and consumption policy"),
    ("absenteeism","Absenteeism","HR","%","Absent scheduled days / scheduled days × 100","Approved roster + attendance exceptions"),
    ("payroll_accuracy","Payroll accuracy","HR","%","Error-free records / audited records × 100","Payroll audit outcome records"),
    ("aop_gap","Annual operating plan gap","Management","PKR","Actual net sales minus approved annual plan","Approved AOP and invoiced sales"),
    ("forecast_accuracy","Forecast accuracy","Management","%","Approved forecast error convention","Forecast version and actuals"),
    ("competition_share","Market share","Management","%","Brand sales / total market sales × 100","Approved external category/market source"),
]
for code,label,dep,unit,formula,source in PENDING:
    ITEMS.append(D(code,label,dep,unit,formula,"Pending approval","No calculation until approved source exists",source,(),1440,status="pending"))
DEFINITIONS = {item.code:item for item in ITEMS}
assert len(DEFINITIONS)==len(ITEMS)

# Code, display role, exact allowed scope kinds, tools. Empty tools are a
# registered but deliberately disabled profile; no substitute broad permission.
AGENTS = [
 ("ceo","CEO",("tenant","entity"),("reviewed_order_value","reviewed_orders","released_output_units","osa","perfect_store","tickets_opened","response_sla","resolution_sla")),
 ("sales_director","Sales Director",("tenant","entity","territory"),("reviewed_order_value","reviewed_orders","reviewed_units","planned_calls","visit_completion")),
 ("nsm","National Sales Manager",("territory",),("reviewed_order_value","reviewed_orders","reviewed_units","visit_completion")),
 ("rsm","Regional Sales Manager",("territory",),("reviewed_orders","reviewed_order_value","visit_completion")),
 ("tsm","Territory Sales Manager",("territory",),("reviewed_orders","reviewed_units","visit_completion","osa")),
 ("asm","Area Sales Manager",("territory",),("reviewed_orders","reviewed_units","visit_completion")),
 ("sales_officer","Sales Officer",(),()),
 ("merchandiser","Merchandiser",(),()),
 ("distributor","Distributor",("distributor",),("reviewed_orders","reviewed_units")),
 ("retailer","Retailer / Shopkeeper",("outlet",),("reviewed_orders","reviewed_units")),
 ("cfo","CFO / Finance Manager",("entity",),("journal_count","gl_income_net","gl_expense_net","gl_balance_gap","posted_claim_accrual")),
 ("accountant","Accountant",("entity",),("journal_count","gl_balance_gap")),
 ("recovery","Recovery Officer",(),()),
 ("supply_chain","Supply Chain Manager",("entity","warehouse"),("released_output_units",)),
 ("warehouse_manager","Warehouse Manager",("warehouse",),("released_output_units",)),
 ("store_keeper","Store Keeper",(),()),
 ("driver","Driver",(),()),
 ("hr_manager","HR Manager",("entity",),("recorded_presence",)),
 ("hr_executive","HR Executive",("entity",),("recorded_presence",)),
 ("designer","Designer / Agency",("campaign",),("artwork_approvals",)),
 ("support_engineer","Support Engineer",("tenant",),("tickets_opened","response_sla","resolution_sla","mean_resolution_minutes","sync_failures")),
]
AGENT_CONFIG = {code:{"code":code,"label":label,"scopes":list(scopes),"tools":list(tools),
    "version":1,"enabled":bool(tools),"mode":"read_only","prompt_version":"status-focus-v1"}
    for code,label,scopes,tools in AGENTS}
assert len(AGENT_CONFIG)==21
