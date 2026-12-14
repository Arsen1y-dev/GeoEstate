export function ListingReview({ savedOnly = false }: { savedOnly?: boolean }) {
  return <div className="listing-review">
    <p>{savedOnly ? 'Цена была заметно ниже оценки в радаре.' : 'Цена заметно ниже оценки модели.'} Причина неизвестна. Проверьте:</p>
    <ul className="list-disc ps-5">
      <li>Вся квартира или только доля.</li>
      <li>Обычная продажа или торги со стартовой ценой.</li>
      <li>Условия продажи и полная стоимость.</li>
    </ul>
  </div>;
}
