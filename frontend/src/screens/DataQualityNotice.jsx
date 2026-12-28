// Tells the user when rows in their file were ignored or may be double-counted
import { useState } from 'react'
import { ChevronDown } from 'lucide-react'
import { FlagIcon, pluralize } from './tradeReportHelpers'

export default function DataQualityNotice({
  unmatchedSells = [],
  unmatchedSellCount = 0,
  duplicates = [],
  duplicateCount = 0,
}) {
  const [showDetails, setShowDetails] = useState(false)
  if (unmatchedSellCount === 0 && duplicateCount === 0) return null

  const messages = [...unmatchedSells, ...duplicates].map((w) => w.message).filter(Boolean)
  const hiddenCount = unmatchedSellCount + duplicateCount - messages.length

  return (
    <div className="bg-zinc-900 border border-yellow-500/30 rounded-xl p-6 mb-6">
      <div className="flex gap-4">
        <FlagIcon variant="warning" />
        <div className="flex-1 min-w-0">
          <h2 className="font-semibold text-white mb-1">Check your file</h2>
          {unmatchedSellCount > 0 && (
            <p className="text-zinc-400 text-sm">
              {pluralize(unmatchedSellCount, 'sell has', 'sells have')} no matching buy, so{' '}
              {unmatchedSellCount === 1 ? 'it was' : 'they were'} left out of your results.
              Your export may start after you bought those shares.
            </p>
          )}
          {duplicateCount > 0 && (
            <p className="text-zinc-400 text-sm mt-1">
              {pluralize(duplicateCount, 'trade appears', 'trades appear')} more than once with the
              same date, price, and shares. Every copy was counted, so remove any that are repeats.
            </p>
          )}
          {messages.length > 0 && (
            <>
              <button
                type="button"
                onClick={() => setShowDetails((v) => !v)}
                aria-expanded={showDetails}
                className="mt-3 flex items-center gap-2 text-zinc-400 text-sm hover:text-white transition-colors"
              >
                <ChevronDown
                  className={`w-4 h-4 transition-transform ${showDetails ? 'rotate-180' : ''}`}
                />
                {showDetails ? 'Hide' : 'Show'} details
              </button>
              {showDetails && (
                <ul className="mt-3 space-y-1 max-h-64 overflow-y-auto text-sm text-zinc-400">
                  {messages.map((message, i) => (
                    <li key={i}>{message}</li>
                  ))}
                  {hiddenCount > 0 && <li>…and {hiddenCount} more</li>}
                </ul>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  )
}
