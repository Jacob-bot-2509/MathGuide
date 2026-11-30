import { describe, expect, it } from 'vitest'
import { sanitizeGeoGebraCommands } from './geogebraWhitelist'

describe('GeoGebra bracket command validation', () => {
  it('rejects unknown bracket commands, including nested calls', () => {
    expect(sanitizeGeoGebraCommands(['SetColor[A,1,0,0]'])).toEqual([])
    expect(sanitizeGeoGebraCommands(['P=Point[SetColor[A,1,0,0]]'])).toEqual([])
  })

  it('does not treat a scalar as an authorized function', () => {
    expect(sanitizeGeoGebraCommands(['UnknownCmd=1', 'p=Point(UnknownCmd(1))']))
      .toEqual(['UnknownCmd=1'])
  })

  it('keeps permitted bracket commands', () => {
    expect(sanitizeGeoGebraCommands(['A=(0,0)', 'B=(1,1)', 's=Segment[A,B]']))
      .toEqual(['A=(0,0)', 'B=(1,1)', 's=Segment[A,B]'])
  })
})
