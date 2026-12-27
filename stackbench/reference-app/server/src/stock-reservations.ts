import type { StoreSession } from "./store.js";
import { Stock } from "./models.js";

type StockModel = Pick<typeof Stock, "findOneAndUpdate" | "updateOne">;

export async function reserveWithModel(model: StockModel, itemId: string, quantity: number, session?: StoreSession) {
  const warehouseIds: string[] = [];
  for (let index = 0; index < quantity; index += 1) {
    const stock = await model.findOneAndUpdate(
      { item_id: itemId, quantity: { $gte: 1 } },
      { $inc: { quantity: -1 } },
      { sort: { quantity: -1 }, ...(session ? { session } : {}) },
    );
    if (!stock) {
      await releaseWithModel(model, itemId, warehouseIds, session);
      return null;
    }
    warehouseIds.push(String(stock.warehouse_id));
  }
  return warehouseIds;
}

export async function releaseWithModel(model: StockModel, itemId: string,
  warehouseIds: string[], session?: StoreSession) {
  for (const warehouseId of warehouseIds) {
    await model.updateOne({ item_id: itemId, warehouse_id: warehouseId },
      { $inc: { quantity: 1 } }, session ? { session } : {});
  }
}

export function reserveStock(itemId: string, quantity: number, session?: StoreSession) {
  return reserveWithModel(Stock, itemId, quantity, session);
}

export function releaseStock(itemId: string, warehouseIds: string[], session?: StoreSession) {
  return releaseWithModel(Stock, itemId, warehouseIds, session);
}
