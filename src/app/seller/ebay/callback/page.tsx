import { EbayCallback } from "@/components/seller/ebay-callback";

type Params = { code?: string; state?: string; error?: string; error_description?: string };

export default async function EbayCallbackPage({ searchParams }: { searchParams: Promise<Params> }) {
  const params = await searchParams;
  return (
    <EbayCallback
      code={params.code ?? ""}
      state={params.state ?? ""}
      declined={params.error_description || params.error || ""}
    />
  );
}
