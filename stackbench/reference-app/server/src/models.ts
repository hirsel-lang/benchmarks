import { StoreCollection } from "./store.js";

// Fixed-shape contract tables shared with the benchmark observer:
// `item`, `warehouse`, and `stock` use exact field names read/written directly
// against Hirsel Store. Order-data contract tables (`order_*`) are projected
// atomically on every commit in `store.ts`.

export const Item = new StoreCollection({
  table: "item",
  unique: [["name"]],
  defaults: () => ({
    description: "",
    category: "Uncategorized",
    variants: [],
    bundleComponents: [],
  }),
});

export const Warehouse = new StoreCollection({
  table: "warehouse",
  defaults: () => ({}),
});

export const Stock = new StoreCollection({
  table: "stock",
  unique: [["item_id", "warehouse_id"]],
  defaults: () => ({ quantity: 0 }),
});

export const User = new StoreCollection({
  table: "users",
  unique: [["username"]],
  timestamps: true,
  defaults: () => ({
    isAdmin: false,
    isStaff: false,
    roles: [],
    creditMinor: 0,
  }),
});

export const Cart = new StoreCollection({
  table: "carts",
  unique: [["userId"]],
  timestamps: true,
  dateFields: ["inactiveExpiresAt"],
  nestedDateFields: { items: ["reservationExpiresAt"] },
  defaults: () => ({
    items: [],
    promotionCode: "",
    discount: 0,
    inactiveExpiresAt: null,
  }),
});

export const Order = new StoreCollection({
  table: "orders",
  timestamps: true,
  defaults: () => ({
    items: [],
    status: "pending",
    discount: 0,
    refundTotal: 0,
    creditMinor: 0,
    externalMinor: 0,
  }),
});

export const Review = new StoreCollection({
  table: "reviews",
  unique: [["itemId", "userId"]],
  timestamps: true,
  defaults: () => ({ comment: "" }),
});
