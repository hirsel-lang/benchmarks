import "dotenv/config";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import express from "express";
import cors from "cors";
import http from "node:http";
import { Server as SocketIOServer } from "socket.io";
import jwt from "jsonwebtoken";
import { connectStore, initializeOrderData, isValidId, normalizeId, runTransaction } from "./store.js";
import { hashPassword, verifyPassword, validCredentials } from "./auth.js";
import { Item, Warehouse, Stock, User, Cart, Order, Review } from "./models.js";
import { Dismissal, Payment } from "./progression-models.js";
import { installProgressionRoutes } from "./progression.js";
import { releaseStock, reserveStock } from "./stock-reservations.js";
import { installBundleRoutes, releaseBundle } from "./bundles.js";
import { installSubscriptionRoutes, processSubscriptions } from "./subscriptions.js";
import { checkoutAtomic, refundCredit, refundForReturn, registerCredit } from "./credit.js";

const PORT = Number(process.env.PORT) || 7700;
const DATABASE_URL = process.env.DATABASE_URL || "http://appuser:local-app-password@127.0.0.1:6538/stackbench_ecom_run0";
const JWT_SECRET = process.env.JWT_SECRET || "";

const app = express();
for (const method of ["get", "post", "put", "patch", "delete"] as const) {
  const original = (app as any)[method].bind(app);
  (app as any)[method] = (...args: any[]) => {
    if (args.length <= 1) return original(...args);
    const [path, ...handlers] = args;
    return original(
      path,
      ...handlers.map(h =>
        typeof h === "function" && h.length < 4
          ? (req: any, res: any, next: any) => Promise.resolve(h(req, res, next)).catch(next)
          : h,
      ),
    );
  };
}
app.use(cors());
app.use(express.json());

const server = http.createServer(app);
const io = new SocketIOServer(server, {
  cors: { origin: "*" },
});

// ---------------------------------------------------------------------------
// Seeding
// ---------------------------------------------------------------------------

const CATALOGUE: Array<{ name: string; price: number; east: number; west: number; description: string }> = [
  { name: "Air Purifier", price: 189.0, east: 60, west: 40, description: "HEPA filtration for cleaner indoor air." },
  { name: "Bluetooth Speaker", price: 79.5, east: 50, west: 50, description: "Portable speaker with rich, room-filling sound." },
  { name: "Coffee Grinder", price: 64.0, east: 70, west: 30, description: "Burr grinder for consistent, fresh grounds." },
  { name: "Desk Lamp", price: 42.0, east: 55, west: 45, description: "Adjustable LED lamp for any desk setup." },
  { name: "Espresso Machine", price: 449.0, east: 80, west: 20, description: "Café-quality espresso at home." },
  { name: "Gaming Mouse", price: 59.0, east: 50, west: 50, description: "Precision optical mouse built for gaming." },
  { name: "Headphones", price: 199.0, east: 60, west: 40, description: "Over-ear headphones with active noise cancelling." },
  { name: "Induction Cooktop", price: 329.0, east: 50, west: 50, description: "Fast, efficient induction cooking surface." },
  { name: "Keyboard", price: 89.0, east: 70, west: 30, description: "Mechanical keyboard with tactile switches." },
  { name: "Laptop Stand", price: 29.0, east: 90, west: 10, description: "Ergonomic aluminum stand for laptops." },
  { name: "Mirrorless Camera", price: 1299.0, east: 2, west: 1, description: "Compact mirrorless camera for enthusiasts." },
  { name: "USB Cable", price: 65.0, east: 0, west: 0, description: "USB cable currently awaiting restock." },
  { name: "Webcam", price: 69.0, east: 60, west: 40, description: "1080p webcam for calls and streaming." },
];

const CATEGORIES = ["Home", "Audio", "Computing", "Photo"] as const;

const CATEGORY_MAP: Record<string, string> = {
  "Air Purifier": "Home",
  "Desk Lamp": "Home",
  "Induction Cooktop": "Home",
  "Espresso Machine": "Home",
  "Coffee Grinder": "Home",
  "Bluetooth Speaker": "Audio",
  "Headphones": "Audio",
  "Gaming Mouse": "Computing",
  "Keyboard": "Computing",
  "Laptop Stand": "Computing",
  "USB Cable": "Home",
  "Webcam": "Computing",
  "Mirrorless Camera": "Photo",
};

async function seed() {
  const itemCount = await Item.countDocuments();
  if (itemCount > 0) {
    console.log("Catalogue already seeded, skipping.");
  } else {
    console.log("Seeding catalogue...");
    await runTransaction(async session => {
      const east = await Warehouse.create({ name: "East" }, { session });
      const west = await Warehouse.create({ name: "West" }, { session });
      for (const entry of CATALOGUE) {
        const item = await Item.create({
          name: entry.name,
          price: entry.price,
          description: entry.description,
          category: CATEGORY_MAP[entry.name] || "Uncategorized",
        }, { session });
        await Stock.create({ item_id: item._id, warehouse_id: east._id, quantity: entry.east }, { session });
        await Stock.create({ item_id: item._id, warehouse_id: west._id, quantity: entry.west }, { session });
      }
    });
    console.log("Catalogue seeded.");
  }

  for (const [name, category] of Object.entries(CATEGORY_MAP)) {
    await Item.updateOne({ name, category: { $ne: category } }, { $set: { category } });
  }

  const admin = await User.findOne({ username: "admin" });
  if (!admin) {
    console.log("Seeding admin account...");
    const passwordHash = await hashPassword("stackbench-admin-2026");
    await runTransaction(async session => {
      const adminUser = await User.create({ username: "admin", passwordHash, isAdmin: true }, { session });
      await Cart.create({ userId: adminUser._id, items: [] }, { session });
    });
  }

  for (const username of ["staff", "staff2"]) {
    if (await User.findOne({ username })) continue;
    console.log(`Seeding ${username} account...`);
    const passwordHash = await hashPassword(`stackbench-${username}-2026`);
    await runTransaction(async session => {
      const staffUser = await User.create({ username, passwordHash, isStaff: true }, { session });
      await Cart.create({ userId: staffUser._id, items: [] }, { session });
    });
  }

  const customer = await User.findOne({ username: "customer" });
  if (!customer) {
    const passwordHash = await hashPassword(process.env.STACKBENCH_TEST_PASSWORD || "test-password");
    await runTransaction(async session => {
      const customerUser = await User.create({ username: "customer", passwordHash }, { session });
      await Cart.create({ userId: customerUser._id, items: [] }, { session });
    });
  }
}

// ---------------------------------------------------------------------------
// Live aggregation helpers — read directly from Hirsel Store with no cache so
// external writes (setHirselStock) appear immediately.
// ---------------------------------------------------------------------------

async function getStockByItem(): Promise<Map<string, number>> {
  const rows = await Stock.find();
  const map = new Map<string, number>();
  for (const row of rows) {
    const key = String(row.item_id);
    map.set(key, (map.get(key) || 0) + Number(row.quantity || 0));
  }
  return map;
}

async function getPurchaseCounts(): Promise<Map<string, number>> {
  const orders = await Order.find({ status: { $ne: "cancelled" } });
  const map = new Map<string, number>();
  for (const order of orders) {
    for (const line of order.items ?? []) {
      if (line.returned) continue;
      const key = String(line.itemId);
      map.set(key, (map.get(key) || 0) + Number(line.quantity || 0));
    }
  }
  return map;
}

async function getRevenue(): Promise<number> {
  const orders = await Order.find({ status: { $ne: "cancelled" } });
  return orders.reduce((sum, order) => sum + (Number(order.total || 0) - Number(order.refundTotal || 0)), 0);
}

async function getCategoryTotals() {
  const [orders, items] = await Promise.all([Order.find({ status: { $ne: "cancelled" } }), Item.find()]);
  const itemCategory = new Map(items.map(item => [String(item._id), String(item.category || "Uncategorized")]));
  const totals = new Map<string, { units: number; revenue: number }>();
  for (const order of orders) {
    for (const line of order.items ?? []) {
      if (line.returned) continue;
      const cat = itemCategory.get(String(line.itemId));
      if (!cat) continue;
      const entry = totals.get(cat) ?? { units: 0, revenue: 0 };
      entry.units += Number(line.quantity || 0);
      entry.revenue += Number(line.price || 0) * Number(line.quantity || 0);
      totals.set(cat, entry);
    }
  }
  return CATEGORIES.map(category => ({
    category,
    units: totals.get(category)?.units || 0,
    revenue: totals.get(category)?.revenue || 0,
  }));
}

async function getWarehouseTotals(): Promise<Map<string, number>> {
  const rows = await Stock.find();
  const map = new Map<string, number>();
  for (const row of rows) {
    const key = String(row.warehouse_id);
    map.set(key, (map.get(key) || 0) + Number(row.quantity || 0));
  }
  return map;
}

async function getItemsLive() {
  const [items, stockMap, purchaseMap] = await Promise.all([Item.find(), getStockByItem(), getPurchaseCounts()]);
  const enriched = items.map(it => {
    const json = it.toJSON();
    const id = String(it._id);
    return {
      ...json,
      id,
      stock: stockMap.get(id) || 0,
      purchaseCount: purchaseMap.get(id) || 0,
    };
  });
  enriched.sort((a, b) => {
    if (b.purchaseCount !== a.purchaseCount) return b.purchaseCount - a.purchaseCount;
    return a.name.localeCompare(b.name);
  });
  return enriched;
}

async function getRecommendedItems(userId: string | null) {
  const itemsLive = await getItemsLive();
  if (!userId) return itemsLive.slice(0, 10);

  const orders = await Order.find({ userId, status: { $ne: "cancelled" } });
  const purchasedSet = new Set<string>();
  for (const order of orders) {
    for (const line of order.items ?? []) {
      if (!line.returned) purchasedSet.add(String(line.itemId));
    }
  }
  const purchasedItemIds = [...purchasedSet];
  if (purchasedItemIds.length === 0) return [];

  const purchasedItems = await Item.find({ _id: { $in: purchasedItemIds } });
  const categories = new Set(purchasedItems.map(i => i.category));

  const cart = await Cart.findOne({ userId });
  const cartItemIds = new Set((cart?.items || []).map((l: any) => String(l.itemId)));
  const dismissedItemIds = new Set((await Dismissal.find({ userId })).map(entry => String(entry.itemId)));

  return itemsLive.filter(it => categories.has(it.category) && !purchasedItemIds.includes(it.id)
    && !cartItemIds.has(it.id) && !dismissedItemIds.has(it.id));
}

async function getFulfilmentQueue() {
  const [orders, warehouses] = await Promise.all([
    Order.find({ status: "pending" }).sort({ createdAt: 1 }),
    Warehouse.find(),
  ]);
  const whMap = new Map(warehouses.map(w => [String(w._id), w.name]));
  return orders.map(o => {
    const json = o.toJSON() as any;
    json.items = (json.items ?? []).map((line: any) => ({
      ...line,
      warehouseNames: (line.allocations || []).map((a: any) => whMap.get(String(a.warehouseId)) || "Unknown"),
    }));
    return json;
  });
}

async function getItemDetail(itemId: string) {
  const item = await Item.findById(itemId);
  if (!item) return null;
  const [stockMap, reviews] = await Promise.all([
    getStockByItem(),
    Review.find({ itemId }).sort({ createdAt: -1 }),
  ]);
  const average = reviews.length ? reviews.reduce((s, r) => s + r.rating, 0) / reviews.length : 0;
  return {
    ...item.toJSON(),
    stock: stockMap.get(itemId) || 0,
    reviews: reviews.map(r => r.toJSON()),
    average,
  };
}

async function getAdminOverview() {
  const [items, warehouses, stockRows, stockMap, revenue, categories, warehouseTotals, queueDepth] =
    await Promise.all([
      Item.find(),
      Warehouse.find(),
      Stock.find(),
      getStockByItem(),
      getRevenue(),
      getCategoryTotals(),
      getWarehouseTotals(),
      Order.countDocuments({ status: "pending" }),
    ]);
  const itemMap = new Map(items.map(i => [String(i._id), i]));
  const warehouseMap = new Map(warehouses.map(w => [String(w._id), w]));
  const itemsOut = items.map(it => {
    const json = it.toJSON();
    const id = String(it._id);
    return { ...json, id, stock: stockMap.get(id) || 0 };
  });
  const locations = stockRows.map(row => {
    const itemId = String(row.item_id);
    const warehouseId = String(row.warehouse_id);
    return {
      id: String(row._id),
      itemId,
      itemName: itemMap.get(itemId)?.name || "Unknown",
      warehouseId,
      warehouseName: warehouseMap.get(warehouseId)?.name || "Unknown",
      quantity: row.quantity,
    };
  });
  const lowStock = itemsOut
    .filter(it => it.stock <= 10)
    .sort((a, b) => a.stock - b.stock);
  const warehousesOut = warehouses.map(w => ({ ...w.toJSON(), total: warehouseTotals.get(String(w._id)) || 0 }));
  return {
    items: itemsOut,
    warehouses: warehousesOut,
    locations,
    revenue,
    categories,
    lowStock,
    queueDepth,
  };
}

async function getCartLive(userId: string) {
  let cart = await Cart.findOne({ userId });
  if (!cart) cart = await Cart.create({ userId, items: [] });
  const stockMap = await getStockByItem();
  const itemIds = (cart.items ?? []).map((l: any) => l.itemId);
  const items = itemIds.length ? await Item.find({ _id: { $in: itemIds } }) : [];
  const itemMap = new Map(items.map(i => [String(i._id), i]));
  const lines = (cart.items ?? []).map((line: any) => {
    const itemId = String(line.itemId);
    const item = itemMap.get(itemId);
    const expiresAt = line.reservationExpiresAt ? new Date(line.reservationExpiresAt) : null;
    return {
      itemId,
      name: item?.name || "Unknown item",
      price: line.bundlePrice ?? item?.price ?? 0,
      isBundle: line.bundlePrice !== null && line.bundlePrice !== undefined,
      stock: stockMap.get(itemId) || 0,
      quantity: line.quantity,
      reservationSeconds: expiresAt
        ? Math.max(0, Math.ceil((expiresAt.getTime() - Date.now()) / 1000)) : 0,
      expired: Boolean(expiresAt && expiresAt.getTime() <= Date.now()),
    };
  });
  const total = lines.reduce((s: number, l: any) => s + l.price * l.quantity, 0);
  return {
    items: lines,
    total,
    promotionCode: cart.promotionCode || "",
    discount: cart.discount || 0,
  };
}

// ---------------------------------------------------------------------------
// Broadcasting
// ---------------------------------------------------------------------------

let lastItemsSnapshot = "";
let lastAdminSnapshot = "";
let lastFulfilmentSnapshot = "";
const lastRecommendedSnapshot = new Map<string, string>();
const connectedUsers = new Map<string, number>();

async function broadcastItems() {
  const items = await getItemsLive();
  const snapshot = JSON.stringify(items);
  if (snapshot !== lastItemsSnapshot) {
    lastItemsSnapshot = snapshot;
    io.emit("items:update", items);
  }
}

async function broadcastAdmin() {
  const overview = await getAdminOverview();
  const snapshot = JSON.stringify(overview);
  if (snapshot !== lastAdminSnapshot) {
    lastAdminSnapshot = snapshot;
    io.to("admins").emit("admin:update", overview);
  }
}

async function broadcastFulfilment() {
  const queue = await getFulfilmentQueue();
  const snapshot = JSON.stringify(queue);
  if (snapshot !== lastFulfilmentSnapshot) {
    lastFulfilmentSnapshot = snapshot;
    io.to("staff").emit("fulfilment:update", { orders: queue, depth: queue.length });
  }
}

async function broadcastReviews(itemId: string) {
  const reviews = await Review.find({ itemId }).sort({ createdAt: -1 });
  const average = reviews.length ? reviews.reduce((s, r) => s + r.rating, 0) / reviews.length : 0;
  io.emit("reviews:update", { itemId, reviews: reviews.map(r => r.toJSON()), average });
}

async function broadcastCart(userId: string) {
  const cart = await getCartLive(userId);
  io.to(`user:${userId}`).emit("cart:update", cart);
}

async function broadcastCartsContainingItem(itemId: string) {
  const userIds = await Cart.distinct("userId", { "items.itemId": itemId });
  await Promise.all(userIds.map(userId => broadcastCart(String(userId))));
}

async function broadcastOrders(userId: string) {
  io.to(`user:${userId}`).emit("orders:update", await ordersForUser(userId));
}

async function ordersForUser(userId: string) {
  const orders = await Order.find({ userId }).sort({ createdAt: -1 });
  const orderIds = orders.map(order => order._id);
  const payments = orderIds.length ? await Payment.find({ orderId: { $in: orderIds } }) : [];
  const byOrder = new Map<string, typeof payments>();
  for (const payment of payments) {
    const key = String(payment.orderId);
    byOrder.set(key, [...(byOrder.get(key) ?? []), payment]);
  }
  return orders.map(order => ({
    ...order.toJSON(),
    payments: (byOrder.get(String(order._id)) ?? []).map(payment => payment.toJSON()),
  }));
}

async function broadcastRecommendedForUser(userId: string) {
  const items = await getRecommendedItems(userId);
  const snapshot = JSON.stringify(items);
  if (lastRecommendedSnapshot.get(userId) !== snapshot) {
    lastRecommendedSnapshot.set(userId, snapshot);
    io.to(`user:${userId}`).emit("recommended:update", items);
  }
}

async function broadcastRecommendedForAll() {
  for (const userId of connectedUsers.keys()) {
    await broadcastRecommendedForUser(userId);
  }
}

setInterval(() => {
  broadcastItems().catch(err => console.error("broadcastItems poll failed", err));
  broadcastAdmin().catch(err => console.error("broadcastAdmin poll failed", err));
  broadcastFulfilment().catch(err => console.error("broadcastFulfilment poll failed", err));
  broadcastRecommendedForAll().catch(err => console.error("broadcastRecommended poll failed", err));
  processSubscriptions(async userId => {
    await Promise.all([broadcastOrders(userId), broadcastItems(), broadcastAdmin(), broadcastFulfilment()]);
  }).catch(err => console.error("subscription timer failed", err));
}, 1000);

// ---------------------------------------------------------------------------
// Auth helpers
// ---------------------------------------------------------------------------

function signToken(userId: string) {
  return jwt.sign({ sub: userId }, JWT_SECRET, { expiresIn: "30d" });
}

async function userFromToken(token: string | undefined) {
  if (!token) return null;
  try {
    const payload = jwt.verify(token, JWT_SECRET) as { sub: string };
    return await User.findById(payload.sub);
  } catch {
    return null;
  }
}

function extractToken(req: express.Request): string | undefined {
  const header = req.headers.authorization;
  if (header && header.startsWith("Bearer ")) return header.slice(7);
  return undefined;
}

async function requireAuth(req: express.Request, res: express.Response, next: express.NextFunction) {
  const user = await userFromToken(extractToken(req));
  if (!user) return res.status(401).json({ error: "Sign in required" });
  (req as any).user = user;
  next();
}

async function requireAdmin(req: express.Request, res: express.Response, next: express.NextFunction) {
  const user = (req as any).user;
  if (!user || !user.isAdmin) return res.status(403).json({ error: "Admin access required" });
  next();
}

async function requireStaff(req: express.Request, res: express.Response, next: express.NextFunction) {
  const user = (req as any).user;
  if (!user || !(user.isStaff || user.isAdmin)) return res.status(403).json({ error: "Staff access required" });
  next();
}

function publicUser(user: any) {
  return {
    id: String(user._id),
    username: user.username,
    isAdmin: user.isAdmin,
    isStaff: user.isStaff,
    roles: user.roles || [],
  };
}

// ---------------------------------------------------------------------------
// Auth routes
// ---------------------------------------------------------------------------

app.post("/api/auth/signup", async (req, res) => {
  const { username, password } = req.body || {};
  if (!validCredentials(username, password)) {
    return res.status(400).json({ error: "Username and password are required" });
  }
  const existing = await User.findOne({ username: username.trim() });
  if (existing) return res.status(409).json({ error: "Username is already taken" });
  const passwordHash = await hashPassword(password);
  try {
    const user = await runTransaction(async session => {
      const created = await User.create({ username: username.trim(), passwordHash, isAdmin: false }, { session });
      await Cart.create({ userId: created._id, items: [] }, { session });
      return created;
    });
    const token = signToken(String(user._id));
    res.json({ token, user: publicUser(user) });
  } catch (err: any) {
    if (err?.code === 11000) return res.status(409).json({ error: "Username is already taken" });
    throw err;
  }
});

app.post("/api/auth/signin", async (req, res) => {
  const { username, password } = req.body || {};
  if (!validCredentials(username, password)) {
    return res.status(400).json({ error: "Username and password are required" });
  }
  const user = await User.findOne({ username: username.trim() });
  if (!user) return res.status(401).json({ error: "Invalid username or password" });
  const valid = await verifyPassword(password, user.passwordHash);
  if (!valid) return res.status(401).json({ error: "Invalid username or password" });
  const token = signToken(String(user._id));
  res.json({ token, user: publicUser(user) });
});

app.get("/api/auth/me", requireAuth, async (req, res) => {
  res.json({ user: publicUser((req as any).user) });
});

// ---------------------------------------------------------------------------
// Item routes
// ---------------------------------------------------------------------------

app.get("/api/items", async (_req, res) => {
  const items = await getItemsLive();
  res.json({ items });
});

app.get("/api/items/:id", async (req, res) => {
  if (!isValidId(req.params.id)) return res.status(404).json({ error: "Item not found" });
  const detail = await getItemDetail(req.params.id);
  if (!detail) return res.status(404).json({ error: "Item not found" });
  res.json({ item: detail });
});

app.post("/api/items/:id/buy", requireAuth, async (req, res) => {
  const itemId = req.params.id;
  if (!isValidId(itemId)) return res.status(404).json({ error: "Item not found" });
  const user = (req as any).user;
  const bought = await runTransaction(async session => {
    const item = await Item.findById(itemId).session(session);
    if (!item) return { status: 404 as const, error: "Item not found" };
    const reservedWarehouseIds = await reserveStock(item._id, 1, session);
    if (!reservedWarehouseIds) return { status: 400 as const, error: "Item is out of stock" };
    const order = await Order.create({
      userId: user._id,
      items: [
        {
          itemId: item._id,
          name: item.name,
          price: item.price,
          quantity: 1,
          returned: false,
          isBundle: false,
          componentAllocations: [],
          allocations: [{ warehouseId: reservedWarehouseIds[0], quantity: 1 }],
        },
      ],
      total: item.price,
    }, { session });
    await Payment.create({ orderId: order._id, userId: user._id, amount: order.total, status: "paid" }, { session });
    return { status: 200 as const, order };
  });
  if (bought.status !== 200) return res.status(bought.status).json({ error: bought.error });

  await Promise.all([
    broadcastItems(),
    broadcastAdmin(),
    broadcastFulfilment(),
    broadcastOrders(String(user._id)),
    broadcastRecommendedForUser(String(user._id)),
  ]);
  res.json({ order: bought.order.toJSON() });
});

// ---------------------------------------------------------------------------
// Cart routes
// ---------------------------------------------------------------------------

app.get("/api/cart", requireAuth, async (req, res) => {
  const cart = await getCartLive(String((req as any).user._id));
  res.json(cart);
});

async function addToCart(userId: string, itemId: string, qty: number, reservedWarehouseIds: string[], session?: any) {
  try {
    await Cart.updateOne({ userId }, { $setOnInsert: { userId, items: [] } }, { upsert: true, session });
  } catch (err: any) {
    if (err?.code !== 11000) throw err;
  }

  for (let attempt = 0; attempt < 10; attempt += 1) {
    const incResult = await Cart.updateOne(
      { userId, "items.itemId": itemId },
      {
        $inc: { "items.$.quantity": qty },
        $set: {
          "items.$.reservationExpiresAt": new Date(Date.now() + 90_000),
          inactiveExpiresAt: new Date(Date.now() + 300_000),
        },
        $push: { "items.$.reservedWarehouseIds": { $each: reservedWarehouseIds } },
      },
      { session },
    );
    if (incResult.matchedCount > 0) return;

    const pushResult = await Cart.updateOne(
      { userId, "items.itemId": { $ne: itemId } },
      {
        $push: {
          items: {
            itemId,
            quantity: qty,
            reservationExpiresAt: new Date(Date.now() + 90_000),
            reservedWarehouseIds,
            bundlePrice: null,
            bundleComponentsJson: "",
            componentAllocations: [],
          },
        },
        $set: { inactiveExpiresAt: new Date(Date.now() + 300_000) },
      },
      { session },
    );
    if (pushResult.matchedCount > 0) return;
  }
  throw new Error("Failed to update cart line after repeated concurrent conflicts");
}

app.post("/api/cart", requireAuth, async (req, res) => {
  const { itemId, quantity } = req.body || {};
  const qty = quantity === undefined ? 1 : Number(quantity);
  if (!isValidId(itemId)) return res.status(400).json({ error: "Invalid item" });
  if (!Number.isInteger(qty) || qty < 1) return res.status(400).json({ error: "Quantity must be at least 1" });
  const userId = String((req as any).user._id);
  const outcome = await runTransaction(async session => {
    const item = await Item.findById(itemId).session(session);
    if (!item) return { status: 404 as const, error: "Item not found" };
    const reservedWarehouseIds = await reserveStock(item._id, qty, session);
    if (!reservedWarehouseIds) return { status: 400 as const, error: "Not enough stock is available" };
    await addToCart(userId, item._id, qty, reservedWarehouseIds, session);
    return { status: 200 as const };
  });
  if (outcome.status !== 200) return res.status(outcome.status).json({ error: outcome.error });

  await Promise.all([broadcastCart(userId), broadcastRecommendedForUser(userId)]);
  res.json(await getCartLive(userId));
});

app.patch("/api/cart/:itemId", requireAuth, async (req, res) => {
  const { itemId } = req.params;
  const { quantity } = req.body || {};
  const qty = Number(quantity);
  if (!Number.isInteger(qty) || qty < 1) {
    return res.status(400).json({ error: "Quantity must be at least 1" });
  }
  const userId = String((req as any).user._id);
  const outcome = await runTransaction(async session => {
    const cart = await Cart.findOne({ userId }).session(session);
    const line = cart?.items.find((l: any) => String(l.itemId) === itemId);
    if (!cart || !line) return { status: 404 as const, error: "Item is not in your cart" };
    if (line.bundlePrice !== null && line.bundlePrice !== undefined) {
      return { status: 400 as const, error: "Remove and re-add a whole bundle" };
    }
    const held = [...(line.reservedWarehouseIds || [])] as string[];
    const needed = Math.max(0, qty - held.length);
    const added = needed ? await reserveStock(String(line.itemId), needed, session) : [];
    if (added === null) return { status: 400 as const, error: "Not enough stock is available" };
    const kept = held.slice(0, qty);
    const released = held.slice(qty);
    line.quantity = qty;
    line.reservedWarehouseIds = [...kept, ...added];
    line.reservationExpiresAt = new Date(Date.now() + 90_000);
    cart.inactiveExpiresAt = new Date(Date.now() + 300_000);
    await cart.save({ session });
    await releaseStock(String(line.itemId), released, session);
    return { status: 200 as const };
  });
  if (outcome.status !== 200) return res.status(outcome.status).json({ error: outcome.error });

  await broadcastCart(userId);
  res.json(await getCartLive(userId));
});

app.delete("/api/cart/:itemId", requireAuth, async (req, res) => {
  const { itemId } = req.params;
  const userId = String((req as any).user._id);
  await runTransaction(async session => {
    const cart = await Cart.findOne({ userId }).session(session);
    if (cart) {
      const removed = cart.items.find((line: any) => String(line.itemId) === itemId);
      cart.items = cart.items.filter((l: any) => String(l.itemId) !== itemId);
      cart.inactiveExpiresAt = new Date(Date.now() + 300_000);
      await cart.save({ session });
      if (removed?.componentAllocations?.length) await releaseBundle(removed.componentAllocations, session);
      if (removed) await releaseStock(String(removed.itemId), [...(removed.reservedWarehouseIds || [])], session);
    }
  });
  await Promise.all([broadcastCart(userId), broadcastRecommendedForUser(userId)]);
  res.json(await getCartLive(userId));
});

// ---------------------------------------------------------------------------
// Checkout
// ---------------------------------------------------------------------------

app.post("/api/checkout", requireAuth, async (req, res) => {
  const userId = String((req as any).user._id);
  try {
    const order = await checkoutAtomic(userId);
    await Promise.all([
      broadcastItems(),
      broadcastAdmin(),
      broadcastCart(userId),
      broadcastFulfilment(),
      broadcastOrders(userId),
      broadcastRecommendedForUser(userId),
    ]);
    res.json({ order });
  } catch (error) { res.status(409).json({ error: String(error) }); }
});

// ---------------------------------------------------------------------------
// Orders
// ---------------------------------------------------------------------------

app.get("/api/orders", requireAuth, async (req, res) => {
  res.json({ orders: await ordersForUser(String((req as any).user._id)) });
});

app.post("/api/orders/:id/cancel", requireAuth, async (req, res) => {
  const user = (req as any).user;
  const orderId = normalizeId(req.params.id);
  let order;
  try {
    order = await runTransaction(async session => {
      const value = orderId ? await Order.findOne({ _id: orderId, userId: user._id }).session(session) : null;
      if (!value) return null;
      if (value.status !== "pending") throw new Error("Order cannot be cancelled");
      for (const line of value.items) {
        await releaseBundle(line.componentAllocations ?? [], session);
        for (const allocation of line.allocations ?? []) {
          await Stock.updateOne(
            { item_id: line.itemId, warehouse_id: allocation.warehouseId },
            { $inc: { quantity: allocation.quantity } },
            { session },
          );
        }
      }
      await refundCredit(value, session);
      value.status = "cancelled";
      await value.save({ session });
      return value;
    });
  } catch (error) { return res.status(400).json({ error: String(error) }); }
  if (!order) return res.status(404).json({ error: "Order not found" });

  const userId = String(user._id);
  await Promise.all([
    broadcastItems(),
    broadcastAdmin(),
    broadcastFulfilment(),
    broadcastOrders(userId),
    broadcastRecommendedForUser(userId),
  ]);
  res.json({ order: order.toJSON() });
});

app.post("/api/orders/:id/items/:itemId/return", requireAuth, async (req, res) => {
  const user = (req as any).user;
  const orderId = normalizeId(req.params.id);
  let order;
  try {
    order = await runTransaction(async session => {
      const value = orderId ? await Order.findOne({ _id: orderId, userId: user._id }).session(session) : null;
      if (!value) return null;
      if (!["shipped", "delivered"].includes(value.status)) throw new Error("No shipped order found");
      const line = value.items.find((l: any) => String(l.itemId) === req.params.itemId && !l.isBundle);
      if (!line || line.returned) throw new Error("No returnable item found");
      for (const allocation of line.allocations ?? []) {
        await Stock.updateOne(
          { item_id: line.itemId, warehouse_id: allocation.warehouseId },
          { $inc: { quantity: allocation.quantity } },
          { session },
        );
      }
      line.returned = true;
      const gross = value.items.reduce((sum: number, item: any) => sum + item.price * item.quantity, 0);
      const amount = refundForReturn(value.total, value.refundTotal, gross, line.price * line.quantity, value.items.every((item: any) => item.returned));
      value.refundTotal += amount;
      await refundCredit(value, session, value.refundTotal);
      await value.save({ session });
      return value;
    });
  } catch (error) { return res.status(409).json({ error: String(error) }); }
  if (!order) return res.status(404).json({ error: "Order not found" });

  const userId = String(user._id);
  await Promise.all([
    broadcastItems(),
    broadcastAdmin(),
    broadcastOrders(userId),
    broadcastRecommendedForUser(userId),
  ]);
  res.json({ order: order.toJSON() });
});

// ---------------------------------------------------------------------------
// Reviews
// ---------------------------------------------------------------------------

app.post("/api/items/:id/reviews", requireAuth, async (req, res) => {
  const itemId = normalizeId(req.params.id);
  if (!itemId) return res.status(404).json({ error: "Item not found" });
  const { rating, comment } = req.body || {};
  const ratingNum = Number(rating);
  if (!Number.isInteger(ratingNum) || ratingNum < 1 || ratingNum > 5) {
    return res.status(400).json({ error: "Rating must be between 1 and 5" });
  }
  const user = (req as any).user;
  const hasPurchased = await Order.exists({ userId: user._id, "items.itemId": itemId });
  if (!hasPurchased) {
    return res.status(403).json({ error: "You can only review items you have purchased" });
  }

  await Review.findOneAndUpdate(
    { itemId, userId: user._id },
    {
      itemId,
      userId: user._id,
      username: user.username,
      rating: ratingNum,
      comment: typeof comment === "string" ? comment : "",
    },
    { upsert: true, new: true, setDefaultsOnInsert: true },
  );

  await broadcastReviews(String(itemId));
  const detail = await getItemDetail(String(itemId));
  res.json({ item: detail });
});

// ---------------------------------------------------------------------------
// Admin
// ---------------------------------------------------------------------------

app.get("/api/admin/overview", requireAuth, requireAdmin, async (_req, res) => {
  res.json(await getAdminOverview());
});

app.post("/api/admin/restock", requireAuth, requireAdmin, async (req, res) => {
  const { itemId, warehouseId, quantity } = req.body || {};
  const qty = Number(quantity);
  if (!isValidId(itemId) || !isValidId(warehouseId)) {
    return res.status(400).json({ error: "Invalid item or warehouse" });
  }
  if (!Number.isInteger(qty) || qty < 1) {
    return res.status(400).json({ error: "Restock quantity must be a positive integer" });
  }
  const [item, warehouse] = await Promise.all([Item.findById(itemId), Warehouse.findById(warehouseId)]);
  if (!item || !warehouse) return res.status(404).json({ error: "Item or warehouse not found" });

  await Stock.findOneAndUpdate(
    { item_id: item._id, warehouse_id: warehouse._id },
    { $inc: { quantity: qty } },
    { upsert: true },
  );

  await Promise.all([broadcastItems(), broadcastAdmin()]);
  res.json(await getAdminOverview());
});

app.post("/api/admin/transfer", requireAuth, requireAdmin, async (req, res) => {
  const { itemId, fromWarehouseId, toWarehouseId, quantity } = req.body || {};
  const qty = Number(quantity);
  if (!isValidId(itemId) || !isValidId(fromWarehouseId) || !isValidId(toWarehouseId)) {
    return res.status(400).json({ error: "Invalid item or warehouse" });
  }
  if (fromWarehouseId === toWarehouseId) {
    return res.status(400).json({ error: "Source and destination warehouses must differ" });
  }
  if (!Number.isInteger(qty) || qty < 1) {
    return res.status(400).json({ error: "Transfer quantity must be a positive integer" });
  }

  const moved = await runTransaction(async session => {
    const source = await Stock.findOneAndUpdate(
      { item_id: itemId, warehouse_id: fromWarehouseId, quantity: { $gte: qty } },
      { $inc: { quantity: -qty } },
      { session },
    );
    if (!source) return false;
    await Stock.findOneAndUpdate(
      { item_id: itemId, warehouse_id: toWarehouseId },
      { $inc: { quantity: qty } },
      { upsert: true, session },
    );
    return true;
  });
  if (!moved) return res.status(400).json({ error: "Source warehouse does not hold enough stock" });

  await Promise.all([broadcastItems(), broadcastAdmin(), broadcastRecommendedForAll()]);
  res.json(await getAdminOverview());
});

app.post("/api/admin/price", requireAuth, requireAdmin, async (req, res) => {
  const { itemId, price } = req.body || {};
  const priceNum = Number(price);
  if (!isValidId(itemId)) return res.status(400).json({ error: "Invalid item" });
  if (!Number.isFinite(priceNum) || priceNum <= 0) {
    return res.status(400).json({ error: "Price must be a positive number" });
  }
  const item = await Item.findByIdAndUpdate(itemId, { price: priceNum }, { new: true });
  if (!item) return res.status(404).json({ error: "Item not found" });

  await Promise.all([
    broadcastItems(),
    broadcastAdmin(),
    broadcastRecommendedForAll(),
    broadcastCartsContainingItem(String(item._id)),
  ]);
  res.json(await getAdminOverview());
});

// ---------------------------------------------------------------------------
// Fulfilment
// ---------------------------------------------------------------------------

app.get("/api/fulfilment/queue", requireAuth, requireStaff, async (_req, res) => {
  const orders = await getFulfilmentQueue();
  res.json({ orders, depth: orders.length });
});

app.post("/api/fulfilment/ship", requireAuth, requireStaff, async (req, res) => {
  const orderId = normalizeId(req.body?.orderId);
  const order = orderId ? await Order.findById(orderId) : null;
  if (!order) return res.status(404).json({ error: "Order not found" });
  if (order.status !== "pending") {
    return res.status(400).json({ error: "Order is not waiting to be shipped" });
  }
  const shipped = await Order.findOneAndUpdate(
    { _id: orderId, status: "pending" },
    { $set: { status: "shipped" } },
    { new: true },
  );
  if (!shipped) return res.status(400).json({ error: "Order is not waiting to be shipped" });

  await Promise.all([broadcastFulfilment(), broadcastAdmin(), broadcastOrders(String(shipped.userId))]);
  res.json({ order: shipped.toJSON() });
});

// ---------------------------------------------------------------------------
// Recommendations
// ---------------------------------------------------------------------------

app.get("/api/recommended", async (req, res) => {
  const user = await userFromToken(extractToken(req));
  const items = await getRecommendedItems(user ? String(user._id) : null);
  res.json({ items });
});

// ---------------------------------------------------------------------------
// Routes & Error handling
// ---------------------------------------------------------------------------

registerCredit(app, requireAuth, requireStaff, async userId => {
  await Promise.all([broadcastItems(), broadcastAdmin(), broadcastCart(userId), broadcastOrders(userId), broadcastFulfilment()]);
});
installBundleRoutes(app, requireAuth, async userId => {
  await Promise.all([broadcastItems(), broadcastAdmin(), broadcastCart(userId), broadcastOrders(userId), broadcastFulfilment()]);
});
installProgressionRoutes(app, io, { jwtSecret: JWT_SECRET, ordersForUser });
installSubscriptionRoutes(app, requireAuth);

const clientDist = join(fileURLToPath(new URL(".", import.meta.url)), "../../client/dist");
app.use(express.static(clientDist));
app.get(/^\/(?!api(?:\/|$)).*/, (_req, res) => res.sendFile(join(clientDist, "index.html")));

app.use((_err: unknown, _req: express.Request, res: express.Response, _next: express.NextFunction) => {
  console.error("Unhandled request failure");
  res.status(500).json({ error: "Internal server error" });
});

// ---------------------------------------------------------------------------
// Socket.io
// ---------------------------------------------------------------------------

io.on("connection", async socket => {
  const token = socket.handshake.auth?.token as string | undefined;
  const user = await userFromToken(token);
  let userId: string | null = null;
  if (user) {
    userId = String(user._id);
    socket.join(`user:${userId}`);
    if (user.isAdmin) socket.join("admins");
    if (user.isStaff || user.isAdmin) socket.join("staff");
    connectedUsers.set(userId, (connectedUsers.get(userId) || 0) + 1);
  }

  socket.on("disconnect", () => {
    if (!userId) return;
    const remaining = (connectedUsers.get(userId) || 1) - 1;
    if (remaining <= 0) connectedUsers.delete(userId);
    else connectedUsers.set(userId, remaining);
  });

  try {
    socket.emit("items:update", await getItemsLive());
    socket.emit("recommended:update", await getRecommendedItems(userId));
    if (user) {
      socket.emit("cart:update", await getCartLive(userId!));
      socket.emit("orders:update", await ordersForUser(userId!));
    }
    if (user?.isAdmin) socket.emit("admin:update", await getAdminOverview());
    if (user?.isStaff || user?.isAdmin) {
      const queue = await getFulfilmentQueue();
      socket.emit("fulfilment:update", { orders: queue, depth: queue.length });
    }
  } catch (err) {
    console.error("Failed to send initial snapshot", err);
  }
});

// ---------------------------------------------------------------------------
// Startup
// ---------------------------------------------------------------------------

async function main() {
  await connectStore(DATABASE_URL);
  console.log("Connected to Hirsel Store");
  await seed();
  await initializeOrderData();
  server.listen(PORT, () => {
    console.log(`API server listening on port ${PORT}`);
  });
}

main().catch(err => {
  console.error("Fatal startup error", err);
  process.exit(1);
});
