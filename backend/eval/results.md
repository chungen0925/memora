# Memora search eval

| | precision | recall | F1 | route OK | median latency |
|---|---|---|---|---|---|
| 中文 | 1.00 | 0.99 | 0.99 | 15/15 | 4.1s |
| English | 1.00 | 0.97 | 0.98 | 14/15 | 5.6s |
| **All** | 1.00 | 0.98 | 0.99 | 29/30 | 4.6s |

| case | lang | question | route | P | R | missed | wrong |
|---|---|---|---|---|---|---|---|
| tw-night-market | zh | 台灣的夜市 | mixed | 1.00 | 0.80 | 42_taiwan | — |
| tw-night-market | en | Night markets in Taiwan | mixed | 1.00 | 0.60 | 39_taiwan, 42_taiwan | — |
| beach-sunset | zh | 海邊的夕陽 | semantic | 1.00 | 1.00 | — | — |
| beach-sunset | en | Sunsets at the beach | semantic | 1.00 | 1.00 | — | — |
| taipei-2019 | zh | 2019 年在台北拍的照片 | metadata | 1.00 | 1.00 | — | — |
| taipei-2019 | en | Photos I took in Taipei in 2019 | metadata | 1.00 | 1.00 | — | — |
| tokyo-crossing | zh | 東京的十字路口 | mixed | 1.00 | 1.00 | — | — |
| tokyo-crossing | en | Street crossings in Tokyo | mixed | 1.00 | 1.00 | — | — |
| japan-eating | zh | 在日本吃東西的照片 | mixed | 1.00 | 1.00 | — | — |
| japan-eating | en | Photos of eating in Japan | mixed | 1.00 | 1.00 | — | — |
| dog | zh | 有狗的照片 | semantic | 1.00 | 1.00 | — | — |
| dog | en | Photos with a dog | semantic | 1.00 | 1.00 | — | — |
| mountains | zh | 山景 | semantic | 1.00 | 1.00 | — | — |
| mountains | en | Mountain views | semantic | 1.00 | 1.00 | — | — |
| sri-lanka | zh | 在斯里蘭卡拍的照片 | metadata | 1.00 | 1.00 | — | — |
| sri-lanka | en | Photos from Sri Lanka | metadata | 1.00 | 1.00 | — | — |
| shaved-ice | zh | 刨冰 | semantic | 1.00 | 1.00 | — | — |
| shaved-ice | en | Shaved ice | semantic | 1.00 | 1.00 | — | — |
| follow-up-osaka | zh | 只要大阪的 | metadata | 1.00 | 1.00 | — | — |
| follow-up-osaka | en | Only the ones in Osaka | metadata | 1.00 | 1.00 | — | — |
| text-tofu-sign | zh | 寫著江爸豆花的招牌 | metadata | 1.00 | 1.00 | — | — |
| text-tofu-sign | en | The sign that says 江爸豆花 | metadata | 1.00 | 1.00 | — | — |
| text-lotteria | zh | 有 LOTTERIA 招牌的照片 | metadata | 1.00 | 1.00 | — | — |
| text-lotteria | en | Photos with a LOTTERIA sign | metadata | 1.00 | 1.00 | — | — |
| text-starbucks | zh | 看得到星巴克招牌的照片 | metadata | 1.00 | 1.00 | — | — |
| text-starbucks | en | Photos where you can see a Starbucks sign | metadata | 1.00 | 1.00 | — | — |
| text-takoyaki-shop | zh | 道頓堀那家たこ昌 | metadata | 1.00 | 1.00 | — | — |
| text-takoyaki-shop | en | The Takomasa shop in Dotonbori | **semantic** ✗ | 1.00 | 1.00 | — | — |
| text-vegan | zh | 寫著 vegan 的攤位 | metadata | 1.00 | 1.00 | — | — |
| text-vegan | en | A stall with a vegan sign | semantic | 1.00 | 1.00 | — | — |
