import { StoreCollection } from "./store.js";

export const Profile = new StoreCollection({
  table: "profiles",
  unique: [["userId"]],
  timestamps: true,
});

export const SupportTicket = new StoreCollection({
  table: "support_tickets",
  unique: [["reference"]],
  timestamps: true,
  nestedDateFields: { replies: ["createdAt"] },
  defaults: () => ({
    userId: null,
    email: "",
    status: "new",
    priority: "normal",
    assignee: "",
    orderId: null,
    replies: [],
    refundTotal: 0,
  }),
});

export const Promotion = new StoreCollection({
  table: "promotions",
  unique: [["code"]],
  timestamps: true,
  uppercase: ["code"],
  dateFields: ["start", "end"],
  defaults: () => ({ redemptions: 0, revenue: 0 }),
});

export const Preference = new StoreCollection({
  table: "preferences",
  unique: [["userId"]],
  timestamps: true,
  defaults: () => ({ order: false, stock: false }),
});

export const Notification = new StoreCollection({
  table: "notifications",
  unique: [["userId", "key"]],
  timestamps: true,
});

export const StockAlert = new StoreCollection({
  table: "stock_alerts",
  unique: [["userId", "itemId"]],
  timestamps: true,
  defaults: () => ({ sent: false }),
});

export const ScheduledRestock = new StoreCollection({
  table: "scheduled_restocks",
  timestamps: true,
  dateFields: ["dueAt"],
  defaults: () => ({ status: "pending", source: "scheduled" }),
});

export const StockLedger = new StoreCollection({
  table: "stock_ledgers",
  unique: [["restockId"]],
  timestamps: true,
});

export const ReorderRule = new StoreCollection({
  table: "reorder_rules",
  unique: [["itemId"]],
  timestamps: true,
});

export const Activity = new StoreCollection({
  table: "activities",
  timestamps: true,
});

export const Payment = new StoreCollection({
  table: "payments",
  unique: [["orderId"]],
  timestamps: true,
  defaults: () => ({ status: "paid" }),
});

export const Dismissal = new StoreCollection({
  table: "dismissals",
  unique: [["userId", "itemId"]],
  timestamps: true,
});

export const CartArchive = new StoreCollection({
  table: "cart_archives",
  unique: [["userId"]],
  timestamps: true,
  defaults: () => ({ items: [] }),
});
