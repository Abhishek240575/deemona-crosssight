import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  output: "standalone",
  async redirects() {
    return [{ source: "/connectors", destination: "/integrations", permanent: false }];
  },
};

export default nextConfig;
