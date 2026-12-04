# Ручной синтетический эпизод S2

Сценарий проверяет один товар, собственную и внешнюю цены, подтверждение соответствия, коррекцию и повтор оценки. Для работы нужны локальный RSS, Bash, `curl` и `jq`. Запустите RSS на новой синтетической базе [в Docker Compose](../README.md#запуск-api-в-docker-compose) или [без Docker](../README.md#запуск-api-без-docker). Выполняйте блоки по одному во втором терминале. Все значения искусственные. В примере источник внешнего предложения обозначен как Ozon, сетевые запросы идут к локальному RSS.

## 1. Запишите внешнее предложение

Синтетическая запись с условной страницы продавца LOT-A относится к одному крепежу FICT, M01, длина 31 мм, диаметр 4 мм, резьба R, материал S, покрытие Z. В 11:00 UTC 3 января 2026 г. одна штука доступна в розницу в регионе K, с доставкой за 0 RUB, обычная цена 11 RUB. Вводите идентификатор предложения и продавца отдельно от товарных свойств. Сохраните полученные ID и ревизию.

```bash
set -o pipefail
rss_api=http://127.0.0.1:8000/api/v1
rss_episode=$(mktemp -d /tmp/rss-s2.XXXXXXXX)
cd "$rss_episode"
rss_get() { curl --noproxy '*' -sS --fail-with-body "$rss_api$1"; }
rss_post() {
  curl --noproxy '*' -sS --fail-with-body -H 'Content-Type: application/json' --data-binary "@$2" "$rss_api$1"
}
rss_revision() { rss_get /health | jq -er .revision; }
rss_get /health | jq .

cat > item.json <<'JSON'
{"source":"Ozon","key_scope":"synthetic-pages","external_key":"LOT-A",
 "identity_evidence":[{"source":"synthetic-S2","reference":"LOT-A sample product listing"}]}
JSON
rss_post /external/items item.json | tee item-result.json | jq .
rss_item=$(jq -er .data.external_item_id item-result.json)

jq -n --arg id "$rss_item" '{
  external_item_id:$id, seller_scope:"seller-A", offer_key_scope:"synthetic-seller-offers",
  external_offer_key:"LOT-A",
  variant_evidence:[{source:"synthetic-S2",reference:"LOT-A marking and single-piece offer"}]
}' > offer.json
rss_post /external/offers offer.json | tee offer-result.json | jq .
rss_offer=$(jq -er .data.offer_id offer-result.json)
```

Запишите маркировку, форму, цену и условия вручную в JSON. `known` означает, что значение установлено. Для поля с неизвестным значением используйте `{"state":"unknown"}` и сохраните основание в соответствующем блоке. Не вводите ноль вместо неизвестной доставки.

```bash
cat > properties.json <<'JSON'
{"manufacturer":{"state":"known","value":"FICT"},"mpn":{"state":"known","value":"M01"},
 "length_mm":{"state":"known","value":"31"},"diameter_mm":{"state":"known","value":"4"},
 "thread_type":{"state":"known","value":"R"},"material":{"state":"known","value":"S"},
 "coating":{"state":"known","value":"Z"}}
JSON
cat > area.json <<'JSON'
{"buyer_scope":{"state":"known","value":{"kind":"exact","key":"consumer"}},
 "location_scope":{"state":"known","value":{"kind":"exact","key":"K"}},
 "fulfillment_scope":{"state":"known","value":{"kind":"exact","key":"delivery"}},
 "variant_scope":{"state":"not_applicable"},
 "evidence":[{"source":"synthetic-S2","reference":"Retail delivery to K for one piece"}]}
JSON

jq -n --arg id "$rss_offer" --slurpfile properties properties.json --slurpfile area area.json '
  def k($value): {state:"known",value:$value};
  def e($reference): [{source:"synthetic-S2",reference:$reference}];
  {subject:{kind:"offer",id:$id},event_key:"LOT-A-11h",
   report:{
     observed_at:k("2026-01-03T11:00:00Z"),raw_evidence:e("LOT-A page at 11:00 UTC"),
     variant_properties:($properties[0]+{package_form:k("single"),content_quantity:k("1"),unit:k("шт.")}),
     context:{retail_kind:k("retail"),availability:k("available"),scope:$area[0],evidence:e("Retail in stock")},
     price_facts:{currency:k("RUB"),q:k("1"),n:k("1"),Q:k("1"),unit:k("шт."),
       ordinary:{amount:k("11"),basis:k("whole_acquisition"),evidence:e("LOT-A quote")},
       mandatory_delivery:k("0"),delivery_evidence:e("LOT-A free delivery to K")}
   }}
' > external.json
rss_post /observations external.json | tee external-result.json | jq .
rss_event=$(jq -er .data.event_id external-result.json)
rss_report=$(jq -er .data.report_id external-result.json)
rss_get "/observations?event_id=$rss_event" | jq '.data[0] | {event_id,subject,reports}'
rss_get /catalog | jq .data
rss_get /assortment | jq .data
```

В каталоге и ассортименте пока пусто. Сохранённое наблюдение содержит факт и его происхождение.

## 2. Проверьте каталог и введите собственную цену

Синтетическая маркировка собственной позиции SHOP-A подтверждает тот же товар и форму. Собственная розничная цена в 11:00 UTC 10 RUB за штуку с доставкой за 0 RUB в K. В собственном наблюдении ниже свойства и область совпадают с внешним примером, а происхождение и цена указаны по собственной записи.

```bash
jq -n --slurpfile properties properties.json '
  def e($reference): [{source:"synthetic-shop",reference:$reference}];
  {product:{profile_id:"synthetic_fastener",profile_version:1,properties:$properties[0],evidence:e("SHOP-A marking")},
   trade_item:{content_quantity:{state:"known",value:"1"},unit:{state:"known",value:"шт."},
     package_form:{state:"known",value:"single"},identifiers:[],evidence:e("SHOP-A single-piece form")}}
' > proposal.json
rss_post /catalog/candidates proposal.json | jq .data
```

На новой базе кандидатов нет. По собственной маркировке и подтверждённой форме выберите новый товар и форму. Затем отдельно включите SHOP-A в ассортимент.

```bash
jq --argjson rev "$(rss_revision)" '.+{
  expected_revision:$rev,choice:"new_product_and_ti",
  evidence:[{source:"synthetic-S2",reference:"Reviewed catalogue candidates and SHOP-A markings"}]
}' proposal.json > admission.json
rss_post /catalog/admissions admission.json | tee admission-result.json | jq .
rss_ti=$(jq -er .data.ti_id admission-result.json)

jq -n --arg ti "$rss_ti" --argjson rev "$(rss_revision)" '{
  expected_revision:$rev,action:"include",ti_id:$ti,sku:"SHOP-A",
  reason:"Include verified own position",
  evidence:[{source:"synthetic-shop",reference:"Own price list SHOP-A"}]
}' > include.json
rss_post /assortment/decisions include.json | tee include-result.json | jq .
rss_position=$(jq -er .data.position_id include-result.json)

jq --arg id "$rss_position" '
  def shop($reference): [{source:"synthetic-shop",reference:$reference}];
  .subject={kind:"position",id:$id} | .event_key="SHOP-A-11h"
  | .report.raw_evidence=shop("SHOP-A own price at 11:00 UTC")
  | .report.context.evidence=shop("Own retail in stock")
  | .report.context.scope.evidence=shop("Own retail delivery to K")
  | .report.price_facts.ordinary.amount.value="10"
  | .report.price_facts.ordinary.evidence=shop("SHOP-A own quote")
  | .report.price_facts.delivery_evidence=shop("Own free delivery to K")
' external.json > own.json
rss_post /observations own.json | jq .
```

## 3. Сравните результаты до и после подтверждения

Зарегистрируйте внешнее предложение как кандидата для SHOP-A. Область относится только к сохранённому событию. Запросите оценку на 12:00 UTC по средней обычной цене за штуку, при пределе давности 48 часов и пороге 10%.

```bash
jq -n --arg offer "$rss_offer" --arg event "$rss_event" --arg position "$rss_position" '
  def e($reference): [{source:"synthetic-S2",reference:$reference}];
  {offer_id:$offer,position_id:$position,scope:{kind:"events",event_ids:[$event],evidence:e("LOT-A observation")},
   evidence:e("LOT-A markings are a candidate for SHOP-A")}
' > candidate.json
rss_post /identity/candidates candidate.json | jq .

jq -n --arg position "$rss_position" --slurpfile area area.json '
  def k($value): {state:"known",value:$value};
  {positions:[{position_id:$position,common_unit:k("шт."),quantity_min:k("1"),quantity_max:k("1"),
              currency:k("RUB"),price_mode:k("ordinary"),scope:$area[0],discount_eligibility:[]}],
   evaluation_at:"2026-01-03T12:00:00Z",aggregate:k("mean"),threshold_pct:k("10"),
   own_max_age_seconds:k(172800),external_max_age_seconds:k(172800)}
' > evaluation.json
rss_summary() {
  jq '.data.positions[] | {status,own:.own_cost.display,reference:.reference.display,
    delta_pct:.delta_pct.display,significant,eligible_offer_count,reference_note,reasons,
    offers:[.offer_assessments[] | {result,reasons,event_id,report_ids,identity_decision_ids}]}'
}
rss_post /price-evaluations evaluation.json | tee unconfirmed.json | rss_summary
```

Собственная стоимость равна 10, ориентир пуст. `identity_unconfirmed` в причинах предложения означает, что сохранённое наблюдение пока не участвует в сравнении. Проверьте сохранённую маркировку и форму обеих записей. При доказанном совпадении подтвердите только рассматриваемое событие.

```bash
rss_get "/catalog?id=$rss_ti" | jq .data
rss_get "/observations?event_id=$rss_event" | jq '.data[0].reports[0].report.variant_properties'
jq --arg ti "$rss_ti" --argjson rev "$(rss_revision)" '{
  expected_revision:$rev,subject:{kind:"offer",id:.offer_id},ti_id:$ti,state:"confirmed",
  scope:.scope,replaces:[],
  reason:"Same product and single-piece form confirmed for the recorded event",
  evidence:[{source:"synthetic-S2",reference:"Compared LOT-A and SHOP-A marking, dimensions and form"}]
}' candidate.json > confirm.json
rss_post /identity/decisions confirm.json | jq .
rss_post /price-evaluations evaluation.json | tee confirmed.json | rss_summary
```

Ориентир 11 RUB/шт. Отклонение рассчитывается относительно собственной цены, поэтому `+10%` значимо на включительной границе. `One eligible offer.` показывает, что в расчёте одно предложение. В полном JSON указаны основания собственной цены, условия приобретения, ID событий, сообщений и решений. При необходимости прочитайте решение по ID через `GET /api/v1/identity/decisions?id=...`.

## 4. Исправьте ошибку и повторите эпизод

Пусть синтетическая первичная запись подтверждает, что в 11:00 UTC было 12 RUB, а при вводе ошибочно указали 11. Укажите исправленное сообщение и ID исходного сообщения. Для новой цены в другое время регистрируйте новое наблюдение с другим ключом события.

```bash
jq --arg event "$rss_event" --arg report "$rss_report" --argjson rev "$(rss_revision)" '
  .report.price_facts.ordinary.amount.value="12"
  | .report.raw_evidence=[{source:"synthetic-S2",reference:"Verified original 11:00 quote = 12 RUB"}]
  | .report.price_facts.ordinary.evidence=.report.raw_evidence
  | {expected_revision:$rev,event_id:$event,covered_report_ids:[$report],corrected_report:.report,
     reason:"Transcription error in LOT-A price",
     evidence:[{source:"synthetic-S2",reference:"Checked original synthetic quote"}]}
' external.json > correction.json
rss_post /corrections/observations correction.json | jq .
rss_post /price-evaluations evaluation.json | tee corrected.json | rss_summary
rss_get "/history?entity_type=event&id=$rss_event" | tee history-before.json | jq .data
```

Ожидайте 12 RUB/шт., +20%, один голос. В истории видны исходное 11, исправленное 12, основание и разрешение. В первом терминале выполните `make down` и `make up` с тем же именем проекта Compose. При запуске без Docker остановите RSS через Ctrl+C и выполните `serve` с прежним каталогом данных. Во втором терминале повторите запросы.

```bash
rss_post /price-evaluations evaluation.json | tee repeated.json | rss_summary
rss_get "/history?entity_type=event&id=$rss_event" | tee history-after.json | jq .data
diff -u <(jq -S . corrected.json) <(jq -S . repeated.json)
diff -u <(jq -S . history-before.json) <(jq -S . history-after.json)
```

Пустой вывод обеих команд `diff` подтверждает совпадение оценки и истории. Для следующего наблюдения используйте сохранённые ID позиции и предложения. При изменении цены или условий внесите новый факт и проверьте применимость прежнего решения к новому событию. Для оценки с другим порогом или агрегатом измените `evaluation.json` и выполните только запрос оценки.

Если команда вернула HTTP 409 после изменения данных в другой сессии, прочитайте текущее состояние, повторно сверьте свои основания, затем обновите `expected_revision`. При 422 сверьте имена полей и типы с локальным `/openapi.json`. Перезапуск инструкции целиком рассчитан на новую временную базу.
